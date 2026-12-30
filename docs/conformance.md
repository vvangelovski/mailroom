# Provider conformance

Use `mailroom.conformance.verify_provider` with an isolated fixture factory.
The harness invokes the actual SDK adapter and dispatch classification without
starting a worker or saving decisions. It calls deliver once per scenario.
Use fake transports and synthetic recipients. The helper does not restrict
network access on behalf of a provider.

```python
from mailroom.conformance import verify_provider

results = verify_provider(factory, inspection_delivery, capability="receipt")
assert results["mismatched"] == "held"
```

The factory receives a scenario string and must return a fresh provider.
The job is a synthetic Delivery with its Plan available. See
[the executable fixtures](../verification/conformance.py) for complete examples.

| Scenario | Fixture behavior | Expected outcome |
| --- | --- | --- |
| accepted | Return normally without a value | accepted |
| rejected | Raise Rejected | rejected |
| throttled | Raise Retryable with after=30 | retryable with the original delay |
| lost | Lose the reply and return no evidence | held |
| confirmed | Lose the reply and supply an exact positive observation | confirmed |
| delayed | Return no receipt on first lookup and a matching receipt on the second | confirmed |
| mismatched | Return a receipt for a different key | held |

Choose `send` for submission-only providers, `observed` for a synchronous
boolean probe or `receipt` for a key-bound lookup. Send-only providers run
the first four cases. Boolean probes add confirmed. Receipt providers run
all seven. Lost replies can raise TimeoutError or Uncertain. A matching
receipt needs the original idempotency key and a nonempty reference. The
suite also checks that the stored job and identity survive provider-side
payload mutation. The original SDK check_adapter helper remains available.

The suite checks the integration contract under scripted responses. Test
real authentication, quotas, recipient matching and remote deduplication
independently before trusting a provider.

## Optional SDK contracts

Implement `mailroom.sdk.Provider.deliver(message)` for single writes. A
`ReceiptProvider` also implements `lookup_receipt(message)`. Its positive
receipt must bind the original idempotency key to a nonempty reference.
A missing or mismatched receipt cannot authorize another write.

A native `BatchProvider` implements `send_batch(messages)`. Register an
adapter with a single-send method as well and declare its [capabilities](providers.md#native-batches).
To check mixed responses, call `mailroom.sdk.check_batch(factory, messages)`
with four distinct synthetic Message objects for one tenant and account.
The factory receives "mixed" and returns a disposable adapter. It must
return None, Retryable(), Rejected() and Uncertain() in that order without
changing the input. Do not supply a production adapter. This fixture checks
shape and input integrity. Also test timeouts, response mismatches and the
provider's actual deduplication boundary before relying on it.
