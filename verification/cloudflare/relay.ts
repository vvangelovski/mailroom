import { DurableObject } from "cloudflare:workers";

interface Env {
  POSTMARK_CALLBACK_PASSWORD: string;
  VERIFY_CALLBACK_KEY: string;
  INBOX: DurableObjectNamespace<Inbox>;
}

type Evidence = {
  RecordType: "Delivery";
  MessageID: string;
  Recipient: string;
  Metadata: { mr_attempt: string; mr_proof: string };
};
type Slot = { token: string; expires: number; event?: Evidence };
type Result = { status: number; event?: Evidence };

const lifetime = 240_000;
const limit = 65536;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export class Inbox extends DurableObject<Env> {
  async exchange(
    method: string,
    token: string,
    event?: Evidence,
  ): Promise<Result> {
    return this.ctx.storage.transaction(async (tx) => {
      let slot = await tx.get<Slot>("slot");
      const now = Date.now();
      if (slot && slot.expires <= now) {
        await tx.delete("slot");
        await tx.deleteAlarm();
        slot = undefined;
      }
      if (method === "PUT") {
        if (slot) return { status: 409 };
        const expires = now + lifetime;
        await tx.put("slot", { token, expires });
        await tx.setAlarm(expires);
        return { status: 201 };
      }
      if (!slot || slot.token !== token) return { status: event ? 200 : 404 };
      if (event) {
        if (slot.event) {
          return {
            status:
              JSON.stringify(slot.event) === JSON.stringify(event) ? 200 : 409,
          };
        }
        await tx.put("slot", { ...slot, event });
        return { status: 200 };
      }
      if (method === "DELETE") {
        await tx.delete("slot");
        await tx.deleteAlarm();
        return { status: 204 };
      }
      return slot.event ? { status: 200, event: slot.event } : { status: 204 };
    });
  }

  async alarm() {
    // An old alarm may race a new reservation. Respect the current deadline.
    await this.ctx.storage.transaction(async (tx) => {
      const slot = await tx.get<Slot>("slot");
      if (!slot) return;
      if (slot.expires <= Date.now()) await tx.delete("slot");
      else await tx.setAlarm(slot.expires);
    });
  }
}

function reply(status: number, event?: Evidence) {
  const headers = { "Cache-Control": "no-store" };
  return event
    ? Response.json(event, { status, headers })
    : new Response(null, { status, headers });
}

function matches(value: string, expected: string) {
  const encoder = new TextEncoder();
  const a = encoder.encode(value);
  const b = encoder.encode(expected);
  return a.length === b.length && crypto.subtle.timingSafeEqual(a, b);
}

async function callback(request: Request): Promise<Evidence | Response> {
  if (!request.body || Number(request.headers.get("content-length")) > limit)
    return reply(413);
  const reader = request.body.getReader();
  const bytes = new Uint8Array(limit);
  let size = 0;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    if (size + value.length > limit) {
      await reader.cancel();
      return reply(413);
    }
    bytes.set(value, size);
    size += value.length;
  }
  const data = JSON.parse(
    new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(
      bytes.subarray(0, size),
    ),
  );
  if (data?.RecordType !== "Delivery") return reply(400);
  const attempt = data.Metadata?.mr_attempt;
  if (!attempt) return reply(200); // Provider probes and unrelated sandbox mail.
  const proof = data.Metadata.mr_proof;
  if (
    typeof attempt !== "string" ||
    !uuid.test(attempt) ||
    typeof data.MessageID !== "string" ||
    !uuid.test(data.MessageID) ||
    typeof data.Recipient !== "string" ||
    data.Recipient.length > 320 ||
    typeof proof !== "string" ||
    !/^[0-9a-f]{64}$/.test(proof)
  )
    return reply(400);
  return {
    RecordType: "Delivery",
    MessageID: data.MessageID.toLowerCase(),
    Recipient: data.Recipient,
    Metadata: { mr_attempt: attempt.toLowerCase(), mr_proof: proof },
  };
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    const method = request.method;
    const delivery = pathname === "/delivery" && method === "POST";
    if (
      !delivery &&
      (pathname !== "/attempt" || !["PUT", "GET", "DELETE"].includes(method))
    ) {
      return reply(404);
    }
    const password = env.POSTMARK_CALLBACK_PASSWORD;
    const key = env.VERIFY_CALLBACK_KEY;
    if (
      !password ||
      !key ||
      password.length < 32 ||
      key.length < 32 ||
      password === key
    ) {
      return reply(503);
    }
    const expected = delivery
      ? "Basic " + btoa("postmark:" + password)
      : "Bearer " + key;
    if (!matches(request.headers.get("Authorization") ?? "", expected))
      return reply(403);
    let event: Evidence | undefined;
    if (delivery) {
      try {
        const result = await callback(request);
        if (result instanceof Response) return result;
        event = result;
      } catch {
        return reply(400);
      }
    }
    const token =
      event?.Metadata.mr_attempt ?? request.headers.get("X-Attempt");
    if (!token || !uuid.test(token)) return reply(400);
    const inbox = env.INBOX.getByName("provider-sandbox");
    const result = await inbox.exchange(method, token.toLowerCase(), event);
    return reply(result.status, result.event);
  },
} satisfies ExportedHandler<Env>;
