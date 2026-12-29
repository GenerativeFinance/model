# Replacing an archive after a revocation

For the person who runs the host. `integration: mock`: tried on invented archives only. No tool starts this remotely, and
nothing here deletes a file of yours.

## Four different things

| | Given by | What it means | What it does not mean |
| --- | --- | --- | --- |
| Hidden | `archive.revoke` | No answer, search, count or page shows it. Can be undone | It is still in the file |
| Left out of a new file | `stageCompaction` | The new file never held it. A later `restore` cannot bring it back | The old file still holds it |
| Gone from backups | you | You found and deleted every copy | Nothing here can check that |
| Destroyed on the medium | you, with your provider | Deleted blocks cannot be read | `rm` and SQLite do not promise it |

## What blocks a plan

`planCompaction` only reads. It refuses, or says `blocked`, when

- the scope, the retention policy, the revocations in force or the open checkpoints are not given,
- a hold covers something that is revoked, or unfinished work refers to a version (every digest changes),
- the archive and your list of revocations differ, in either direction,
- the file has an unknown format, a changed or missing part, or a part or snapshot that no version accounts for.

One blocked part blocks the whole run. The plan has counts and digests and names no resource. It is valid for one state of
the archive and of the decisions, and can be carried out once.

## Steps

1. Keep the list of revocations in force **outside** the archive. This is the floor. Open every archive with `floor`.
   Use the subject and effective timestamp of each current revocation. Close existing archive handles when authority changes.
   A restore needs a newer decision after the host has removed the subject from its authoritative floor and reopened the archive.
2. Make a directory for the new file, readable only by the host's user, and not the one the archive is in. It needs free
   space for a second copy of the archive.
3. Call `planCompaction` and have somebody read the counts. Call `stageCompaction` with the ticket as `basis`.
4. Open the candidate with `expectedHead` from the receipt and with `floor`. Ask it a few questions you know the answer to.
5. Stop the host, put the candidate in its place, note the new head, start the host. Readers that noted the old head are
   refused, old cursors are invalid, and evidence from before is reported as `other_history`.
6. Decide on the old file. With it go `-journal`, `-wal` and `-shm` files, copies in backups, volume snapshots, and a
   `.partial` file if a run was killed. The next run with the same plan removes its own `.partial`.

## If something goes wrong

- **A run is killed:** the archive was only read. A file without `.partial` in its name is complete. Run it again.
- **Rollback:** stop the host and open the old file with the current `floor`. What was revoked since is written into it
  before it answers. Close cached readers and open it with the current floor even if the backup already records an older
  revocation for the same subject. Serve filtered history queries. The raw snapshot iterator is for maintenance only.
- **An older backup:** the same. If it holds a `restore` that is newer than a revocation in force, it is refused, because
  nobody can tell which decision holds.
- **`stale`:** a decision or the archive changed meanwhile. Make a new plan.
- **`names_left` in the receipt is not 0:** a name of something revoked still occurs in what stays, for example in a route.
  A person has to look at it.
