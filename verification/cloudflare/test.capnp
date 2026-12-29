using Workerd = import "./node_modules/workerd/workerd.capnp";
const config :Workerd.Config = (
  services = [
    (name = "relay", worker = (
      compatibilityDate = "2026-06-01",
      modules = [(name = "fixture.js", esModule = embed "fixture.js"), (name = "relay.js", esModule = embed "dist/relay.js")],
      durableObjectNamespaces = [(className = "Inbox", uniqueKey = "sandbox-test", enableSql = true)],
      durableObjectStorage = (inMemory = void),
      bindings = [
        (name = "INBOX", durableObjectNamespace = "Inbox"),
        (name = "POSTMARK_CALLBACK_PASSWORD", text = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"),
        (name = "VERIFY_CALLBACK_KEY", text = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
      ]
    )),
    (name = "driver", worker = (
      compatibilityDate = "2026-06-01",
      modules = [(name = "driver.js", esModule = embed "driver.js")],
      bindings = [(name = "FIXTURE", durableObjectNamespace = (className = "Inbox", serviceName = "relay")), (name = "RELAY", service = "relay"), (name = "FILES", service = "exchange")]
    )),
    (name = "exchange", disk = (writable = true))
  ]
);
