// Only the test driver sees this disposable directory. Each PUT is atomic.
export default {
  async test(_, env) {
    for (let i = 0; i < 100; i++) {
      const path = "https://exchange.invalid/" + i;
      const end = Date.now() + 30000;
      let input;
      while (true) {
        const file = await env.FILES.fetch(path + ".in");
        if (file.ok) {
          input = JSON.parse(
            new TextDecoder().decode(await file.arrayBuffer()),
          );
          break;
        }
        if (file.status !== 404 || Date.now() >= end)
          throw Error("driver timeout");
        await scheduler.wait(10);
      }
      if (input === null) return;
      const replies = await Promise.all(
        input.map(async ({ path, ...options }) => {
          if (path === "exerciseExpiry") {
            await env.FIXTURE.getByName("provider-sandbox").exerciseExpiry();
            return { status: 204, body: "" };
          }
          const response = await env.RELAY.fetch(
            "https://relay.invalid" + path,
            options,
          );
          if (response.headers.get("Cache-Control") !== "no-store")
            throw Error("cacheable response");
          return { status: response.status, body: await response.text() };
        }),
      );
      const output = await env.FILES.fetch(path + ".out", {
        method: "PUT",
        body: JSON.stringify(replies),
      });
      if (!output.ok) throw Error("driver output failed");
    }
    throw Error("driver request limit exceeded");
  },
};
