# Postmark callback rehearsal

Use a dedicated Postmark sandbox server. Each enabled rehearsal submits one
extra synthetic inspection email. Postmark counts sandbox sends toward usage.
No HubSpot token or production database is needed for this step.

## What the experiment proves

The maintenance lab submits the same inspection command twice and checks
that only one event exists. A disposable worker commits the attempt and
encodes the message through Anymail. The parent acts as a transport proxy.
It registers the attempt with the relay, sends the request once and closes
the HTTP response without decoding its body. It kills the blocked worker,
advances the lease deadline and starts a new worker against the same
temporary SQLite database. The delivery must be held at this point.

The relay authenticates a real Delivery webhook and buffers it even if it
arrives before restart. Only after receiving this callback does the runner
search Postmark by attempt metadata. It requires one record with the same
message ID, subject and metadata. It then applies the callback twice through
Mailroom's correlation and reconciliation code. One confirmed attempt, one
receipt and zero operator decisions are required.

The test verifies a point-in-time sandbox observation. It does not prove
inbox delivery, future uniqueness or the configuration of an application's
own production webhook. Without a callback there is no lookup fallback.
The disposable test database is destroyed after the run.

## Choose a relay

Use either the [Cloudflare Worker with a Durable Object](cloudflare/README.md)
or the Python service below. Both expose the same endpoints and credentials.
Cloudflare uses transactional storage with an expiration alarm. The Python
service uses process memory. Choose one origin for each sandbox.

## Deploy the Python relay

Use a dedicated HTTPS hostname and a single WSGI process. The public host
needs only [relay.py](relay.py), Python 3.12+ and a WSGI server. It needs
no Django project, Postmark token, GitHub token or database.

1. Generate two independent random secrets of at least 32 characters each.
   Store them in the service environment as POSTMARK_CALLBACK_PASSWORD and
   VERIFY_CALLBACK_KEY. A password manager or two independent invocations
   of `python -c 'import secrets; print(secrets.token_urlsafe(36))'` work.
   Keep values out of source control, logs and command arguments.
2. From the directory containing relay.py, run the following under an
   unprivileged service account with Gunicorn installed in its virtualenv.

   ```sh
   gunicorn --workers 1 --threads 4 --bind 127.0.0.1:8765 'relay:create_app()'
   ```

3. Terminate HTTPS at the reverse proxy. Forward Authorization, X-Attempt
   and Content-Length unchanged. Disable caching and request body logging.
   Expose only the two routes. For example, with Caddy and a dedicated
   DNS record pointing to the host, replace the example hostname below.

   ```caddyfile
   callbacks.example.org {
       @relay path /delivery /attempt
       handle @relay {
           request_body {
               max_size 64KB
           }
           reverse_proxy 127.0.0.1:8765
       }
       respond 404
   }
   ```

4. In the sandbox server's outbound stream, create a Delivery-only webhook
   at `https://callbacks.example.org/delivery`. Configure HTTP Basic username
   `postmark` and password POSTMARK_CALLBACK_PASSWORD. Use the separate HTTP
   authentication fields. Verify the webhook. Authenticated probes without
   an attempt are acknowledged and discarded.
5. In GitHub's `provider-sandbox` environment, add VERIFY_CALLBACK_KEY as a
   **secret** matching the relay. Add VERIFY_CALLBACK_URL as a **variable**
   containing the origin only, e.g. `https://callbacks.example.org`. Set the
   URL last. Keep the webhook password on the relay and Postmark only.

The relay reserves one slot via PUT /attempt. GET and DELETE require the
same attempt header and bearer credential. The slot stores only the attempt,
proof, recipient, message ID and event type in memory for up to four minutes.
Cleanup runs even after a failed assertion. A process restart loses the slot.
Never run multiple replicas or use this fixture as a production event store.

## Run and diagnose

To test a relay after changing credentials, open Provider verification on
`main` and select **Run only Postmark recovery** (`recovery_only`). This
takes precedence if both boxes are checked. Simulation still runs first.
The live job skips HubSpot and the full provider suite, submits at most one
Postmark sandbox message and uploads the recovery report. Missing callback
configuration fails this mode. Leave both boxes unchecked for simulation only.

After configuration, weekly and manual sandbox runs include the rehearsal. Select
Provider verification on main with sandbox enabled to run manually. Removing
VERIFY_CALLBACK_URL disables only the rehearsal. A missing key with a
configured URL fails the job. The summary records a skip when unconfigured.

To run from a trusted local checkout, install the maintenance and verification
dependencies, export the two callback settings plus VERIFY_POSTMARK_TOKEN,
VERIFY_POSTMARK_ID and VERIFY_SENDER, then run from the Mailroom root.

```sh
VERIFY_MODE=sandbox-recovery sh verification/recovery.sh ../django-roomkit
```

Inspect `recovery.json` in the `postmark-recovery` artifact. Polling waits
up to 90 seconds in total for callbacks and 30 seconds for indexing, plus
network time. Callback observation time includes worker restart and polling.
Resolution time starts when the attempt enters the held state.

| Failed stage | Check before another run |
| --- | --- |
| configuration, sandbox_identity, webhook_configuration | Verify the HTTPS origin, credentials, sandbox ID, outbound stream, webhook status and Basic username. |
| registration, cleanup | Check bearer authentication, proxy routing and outstanding reservations. Wait for expiry after an interrupted job. |
| inspection, submission, restart | Check the lab, sender approval and server activity. A send may have succeeded even if the response was lost. |
| callback | Inspect Postmark delivery webhook history and relay availability. Never assume a timeout proves rejection. |
| correlation, provider_audit, reconciliation | Investigate the message ID, metadata and duplicate count before repeating. Keep the delivery held when evidence conflicts. |

Offline CI runs `sh verification/maintenance.sh` against a simulated provider
and the real WSGI inbox without credentials or sockets. It exercises both
happy and failure paths for each dispatcher.
