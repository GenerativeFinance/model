export const audienceOptions = [
  { value: "private", label: "Only me" },
  { value: "organization", label: "Everyone in my organization" },
  { value: "link", label: "Anyone with the link" },
] as const;

export type Audience = (typeof audienceOptions)[number]["value"];

export const describeAudience = (value: string) =>
  audienceOptions.find((option) => option.value === value)?.label ?? "Unknown audience";

export const shareReport = (send: (method: string, path: string, body: unknown) => Promise<{ status: number; body: any }>) =>
  async (reportId: string, audience: Audience) => {
    const reply = await send("POST", `/reports/${reportId}/share`, { audience });
    if (reply.status !== 200) return { ok: false, message: "The report could not be shared." };
    return { ok: true, message: `Visible to: ${describeAudience(reply.body.audience)}` };
  };
