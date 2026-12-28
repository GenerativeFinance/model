"""Generate tiny scripted models for runtime conformance tests. Downloads nothing.

Run with an environment that has `mlx-lm` and `gguf`:

    python tools/tiny_models.py OUT_DIR

Each model is a one-layer Qwen3 network with one-hot embeddings and zeroed attention and MLP outputs, so the next token
depends only on the current token. Its reply is therefore known in advance and identical in every runtime. The models
know nothing: they test loading, templates, streaming, parsing and cancellation, never quality or speed.
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path
from typing import Any

import gguf  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]

from gefi_model.adapters.inference.profiling.canon import Record

SPECIAL = ["<|im_start|>", "<|im_end|>"]
MARKERS = ["<tool_call>", "</tool_call>", "<think>", "</think>"]
CALL = '\n{"name": "read_file", "arguments": {"path": "src/a.py"}}\n'
SCRIPTS = {
    "text": ["Hello", " from", " a", " scripted", " model."],
    "tool": ["<tool_call>", CALL, "</tool_call>"],
    "broken-tool": ["<tool_call>", '\n{"name": "read_file", "arguments": {"path": \n', "</tool_call>"],
    "endless": ["tick ", "tock "],
}
TEMPLATE = """{%- if tools %}<|im_start|>system
You may call one function. Functions:
<tools>
{%- for tool in tools %}
{{ tool | tojson }}
{%- endfor %}
</tools>
Return a call as <tool_call>
{"name": <function-name>, "arguments": <args-json-object>}
</tool_call><|im_end|>
{% endif %}
{%- for message in messages %}<|im_start|>{{ message.role }}
{{ message.content }}
{%- for item in message.tool_calls or [] %}
{%- set tool_call = item.function %}
<tool_call>
{%- set given = tool_call.arguments %}
{"name": "{{ tool_call.name }}", "arguments": {{ given if given is string else given | tojson }}}
</tool_call>
{%- endfor %}<|im_end|>
{% endfor %}
{%- if add_generation_prompt %}<|im_start|>assistant
{% endif %}"""
HEADS, HEAD_DIM, FFN, CONTEXT = 2, 8, 16, 4096


def byte_alphabet() -> Any:
    """GPT-2's printable stand-ins for the 256 byte values."""
    keep = [*range(33, 127), *range(161, 173), *range(174, 256)]
    table, extra = {b: chr(b) for b in keep}, 0
    for value in range(256):
        if value not in table:
            table[value] = chr(256 + extra)
            extra += 1
    return [table[value] for value in range(256)]


def weights(vocab: Any, script: Any) -> Record:
    size = len(vocab)
    following = np.full(size, vocab.index("<|im_end|>"))
    ids = [vocab.index(piece) for piece in script]
    following[vocab.index("Ċ")] = ids[0]  # the prompt ends with "assistant\n"
    for current, after in itertools.pairwise(ids):
        following[current] = after
    if script == SCRIPTS["endless"]:
        following[ids[-1]] = ids[0]
    head = np.zeros((size, size), np.float32)
    head[following, np.arange(size)] = 4.0
    small, inner = np.float32(0.01), HEADS * HEAD_DIM
    return {
        "embed": np.eye(size, dtype=np.float32),
        "head": head,
        "norm": np.ones(size, np.float32),
        "q": np.full((inner, size), small),
        "k": np.full((inner, size), small),
        "v": np.full((inner, size), small),
        "o": np.zeros((size, inner), np.float32),
        "qk_norm": np.ones(HEAD_DIM, np.float32),
        "up": np.full((FFN, size), small),
        "down": np.zeros((size, FFN), np.float32),
    }


def write_mlx(path: Any, vocab: Any, pieces: Any, tensors: Any) -> None:
    import mlx.core as mx  # type: ignore[import-not-found]
    from tokenizers import (  # type: ignore[import-not-found]
        AddedToken,
        Tokenizer,
        decoders,
        models,
        pre_tokenizers,
    )

    path.mkdir(parents=True)
    layer = "model.layers.0."
    names = {
        "model.embed_tokens": "embed",
        "lm_head": "head",
        "model.norm": "norm",
        layer + "self_attn.q_proj": "q",
        layer + "self_attn.k_proj": "k",
        layer + "self_attn.v_proj": "v",
        layer + "self_attn.o_proj": "o",
        layer + "self_attn.q_norm": "qk_norm",
        layer + "self_attn.k_norm": "qk_norm",
        layer + "mlp.gate_proj": "up",
        layer + "mlp.up_proj": "up",
        layer + "mlp.down_proj": "down",
        layer + "input_layernorm": "norm",
        layer + "post_attention_layernorm": "norm",
    }
    mx.save_safetensors(
        str(path / "model.safetensors"),
        {f"{k}.weight": mx.array(tensors[v]) for k, v in names.items()},
        metadata={"format": "mlx"},
    )
    size = len(vocab)
    (path / "config.json").write_text(
        json.dumps(
            {
                "model_type": "qwen3",
                "architectures": ["Qwen3ForCausalLM"],
                "hidden_size": size,
                "num_hidden_layers": 1,
                "intermediate_size": FFN,
                "num_attention_heads": HEADS,
                "num_key_value_heads": HEADS,
                "head_dim": HEAD_DIM,
                "rms_norm_eps": 1e-6,
                "vocab_size": size,
                "max_position_embeddings": CONTEXT,
                "rope_theta": 10000.0,
                "tie_word_embeddings": False,
                "eos_token_id": vocab.index("<|im_end|>"),
            },
            indent=1,
        )
    )
    tokenizer = Tokenizer(models.BPE(vocab={token: i for i, token in enumerate(vocab[:256])}, merges=[]))
    tokenizer.pre_tokenizer, tokenizer.decoder = pre_tokenizers.ByteLevel(add_prefix_space=False), decoders.ByteLevel()
    tokenizer.add_special_tokens([AddedToken(token, special=True, normalized=False) for token in SPECIAL])
    tokenizer.add_tokens([AddedToken(token, special=False, normalized=False) for token in pieces])
    assert tokenizer.get_vocab_size() == size
    assert all(tokenizer.token_to_id(t) == i for i, t in enumerate(vocab))
    tokenizer.save(str(path / "tokenizer.json"))
    (path / "tokenizer_config.json").write_text(
        json.dumps(
            {
                "tokenizer_class": "PreTrainedTokenizerFast",
                "eos_token": "<|im_end|>",
                "chat_template": TEMPLATE,
                "model_max_length": CONTEXT,
            },
            indent=1,
        )
    )


def write_gguf(path: Any, vocab: Any, tensors: Any, pooling: Any = None) -> None:
    writer = gguf.GGUFWriter(str(path), "qwen3")
    writer.add_name("gefi-tiny-scripted")
    for add, value in (
        (writer.add_block_count, 1),
        (writer.add_context_length, CONTEXT),
        (writer.add_embedding_length, len(vocab)),
        (writer.add_feed_forward_length, FFN),
        (writer.add_head_count, HEADS),
        (writer.add_head_count_kv, HEADS),
        (writer.add_key_length, HEAD_DIM),
        (writer.add_value_length, HEAD_DIM),
        (writer.add_rope_freq_base, 10000.0),
        (writer.add_layer_norm_rms_eps, 1e-6),
        (writer.add_file_type, gguf.LlamaFileType.ALL_F32),
    ):
        add(value)
    if pooling is not None:
        writer.add_pooling_type(pooling)
    writer.add_tokenizer_model("gpt2")
    writer.add_tokenizer_pre("qwen2")
    writer.add_token_list(vocab)
    kinds = gguf.TokenType
    writer.add_token_types(
        [
            kinds.NORMAL if i < 256 else kinds.CONTROL if token in SPECIAL else kinds.USER_DEFINED
            for i, token in enumerate(vocab)
        ]
    )
    writer.add_token_merges(["Ġ Ġ"])
    writer.add_eos_token_id(vocab.index("<|im_end|>"))
    writer.add_add_bos_token(False)
    writer.add_chat_template(TEMPLATE)
    names = {
        "token_embd": "embed",
        "output": "head",
        "output_norm": "norm",
        "blk.0.attn_q": "q",
        "blk.0.attn_k": "k",
        "blk.0.attn_v": "v",
        "blk.0.attn_output": "o",
        "blk.0.attn_q_norm": "qk_norm",
        "blk.0.attn_k_norm": "qk_norm",
        "blk.0.ffn_gate": "up",
        "blk.0.ffn_up": "up",
        "blk.0.ffn_down": "down",
        "blk.0.attn_norm": "norm",
        "blk.0.ffn_norm": "norm",
    }
    for name, key in names.items():
        writer.add_tensor(f"{name}.weight", tensors[key])
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()


def main(out: Any) -> None:
    out = Path(out)
    for name, script in SCRIPTS.items():
        pieces = MARKERS + [piece for piece in script if piece not in MARKERS]
        vocab = byte_alphabet() + SPECIAL + pieces
        tensors = weights(vocab, script)
        write_mlx(out / name / "mlx", vocab, pieces, tensors)
        (out / name / "gguf").mkdir(parents=True)
        write_gguf(out / name / "gguf" / "model.gguf", vocab, tensors)
    # The vector of a text is the mean over all its tokens. A server has to read such a text in one piece.
    vocab = byte_alphabet() + SPECIAL + MARKERS
    (out / "vectors" / "gguf").mkdir(parents=True)
    write_gguf(out / "vectors" / "gguf" / "model.gguf", vocab, weights(vocab, MARKERS), gguf.PoolingType.MEAN)
    (out / "template.jinja").write_text(TEMPLATE)


if __name__ == "__main__":
    main(sys.argv[1])
