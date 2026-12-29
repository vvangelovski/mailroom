// Imported only by workerd test. No fixture methods are in the Wrangler entrypoint.
import { Inbox as ProductionInbox } from "./relay.js";
export { default } from "./relay.js";

export class Inbox extends ProductionInbox {
  async exerciseExpiry() {
    const storage = this.ctx.storage;
    const slot = await storage.get("slot");
    if (!slot.event || (await storage.getAlarm()) !== slot.expires)
      throw Error("missing alarm");
    await this.alarm();
    if (
      !(await storage.get("slot")) ||
      (await storage.getAlarm()) !== slot.expires
    ) {
      throw Error("early alarm erased an active reservation");
    }
    await storage.put("slot", { ...slot, expires: Date.now() - 1 });
    await storage.deleteAlarm();
    await this.alarm();
    if (await storage.get("slot")) throw Error("expired evidence retained");
  }
}
