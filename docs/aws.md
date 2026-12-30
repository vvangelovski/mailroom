# Deliver through AWS

Use SQS for a work queue, EventBridge for routing to several systems, and
SES for a single email. The base Django package needs no AWS account,
credentials, broker or monitoring SDK. The [Postmark callback relay](../verification/aws/README.md)
is separate. Leave that stack unchanged.

| Business action | Adapter | What accepted proves | What remains unproven |
| --- | --- | --- | --- |
| Dispatch an inspection to a technician | SQS standard | SQS returned a message ID for this entry | The worker processed it exactly once |
| Group approvals by purchasing team | SQS FIFO | The queue acknowledged the deduplication ID | Each submission created a new entry or retained order across partial failures |
| Announce a purchase approval | EventBridge | The selected bus passed preflight and PutEvents returned an event ID | A rule matched or a subscriber processed it |
| Send an inspection reminder | SES v2 | SES returned a message ID or correlated positive feedback arrived | The human read the message |

## Configure a destination

Install from the checkout with `python -m pip install '.[aws]'`. Use a role
or the default boto3 credential chain. Pin the account resources in trusted
settings. Grant only the actions in use on those resources. Keep client
construction out of migrations and credentials out of events.

```python
from mailroom.contrib.aws import EventBridge, SES, SQS


def reminder(message):
    # Replace this simulator-only example with a tenant-scoped contact lookup.
    return "success@simulator.amazonses.com", "Inspection", "Your visit is booked."


region = "us-east-1"
MAILROOM_DESTINATIONS = {
    ("north", "dispatch"): {
        "adapter": SQS,
        "options": {
            "region": region,
            "queue_url": "https://sqs.us-east-1.amazonaws.com/123456789012/dispatch.fifo",
            "group": "north",
        },
    },
    ("north", "approvals"): {
        "adapter": EventBridge,
        "options": {
            "region": region,
            "bus_arn": "arn:aws:events:us-east-1:123456789012:event-bus/purchases",
            "source": "company.purchases",
        },
    },
    ("north", "reminders"): {
        "adapter": SES,
        "options": {
            "region": region,
            "sender": "dispatch@example.com",
            "configuration_set": "inspection",
            "render": reminder,
        },
    },
}
```

For standard SQS omit `group` and use the standard queue URL. Grant
`sqs:SendMessage`, or `events:DescribeEventBus` plus `events:PutEvents`,
or `ses:SendEmail` as appropriate. Configure the sender identity in the
same region. The managed client sets one total SDK attempt with 3 s connect
and 10 s read timeouts. An injected `sdk` is for testing or trusted clients
configured with the same retry limits.

Use plain `Route` for queues and buses. Each JSON body contains `id` (the
stable delivery key), `operation`, `target` and `payload`. EventBridge uses
the operation as DetailType and the body as Detail. Keep payloads small and
safe for every subscriber. Persist the ID with the consumer's business
transaction. FIFO deduplication has a bounded lifetime. For strict business
ordering, block later revisions at the consumer until gaps are resolved.
See [batch operation](providers.md#native-batches) and
[AWS partial results](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_SendMessageBatch.html).

## Process SES feedback

Use a [Notification](preferences.md) with channel `email`, a topic and
a stable recipient target. The renderer returns one address, subject and
plain text. Resolve the address inside the tenant. A permanent bounce or
complaint blocks that target's email channel, including future notices.
A transient bounce is recorded without a permanent block.

Configure SES event publishing to SNS and subscribe one dedicated SQS
queue per tenant and account with raw delivery disabled. Follow the topic
and queue policies in the [probe template](../verification/aws-probe.yml).
Restrict publishing to the SES configuration set and queue writes to the SNS
topic, including same-account writers. Protect policy changes, subscription
changes and redrive permissions. Grant the poller only receive and delete
access. **The queue policy authenticates the sender.** Never expose this
parser over HTTP or feed it from a shared queue. The HMAC binds the attempt,
address, tenant and account. It cannot authenticate event contents by itself.

```python
from mailroom.contrib.aws import client, poll_ses

consumed = poll_ses(
    sqs=client("sqs", "us-east-1"),
    queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/feedback",
    topic_arn="arn:aws:sns:us-east-1:123456789012:feedback",
    tenant="north",
    account="reminders",
    wait=5,
)
```

Call outside transactions from a supervised process. Each call consumes at
most one notification. An empty poll returns False. A valid Send or Delivery
can resolve an unknown attempt. Delivery means recipient server acceptance.
The consumer deletes only after commit and deduplicates the SNS message ID.
On validation errors, leave the message for redrive. Inspect the dead-letter
queue for stale attempts, wrong account mappings or a rotated Django secret.
Protect feedback bodies as personal data. Preserve the signing key until
outstanding events have drained. Avoid replaying the original send.

## Verify without AWS access

Run the following in a disposable environment. The suite uses botocore
response stubs and an in-process round trip including all three readbacks,
a simulated SES delivery, wrong-account refusal and replay handling.

```sh
python -m pip install '.[aws]' cfn-lint
cfn-lint verification/aws-probe.yml
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_EC2_METADATA_DISABLED=true \
  python -m django test verification.aws_tests trial.test_batch --settings=verification.settings
```

## Optional live probe

Use a disposable account or isolated region with a verified SES sender.
The [CloudFormation stack](../verification/aws-probe.yml) takes no parameters
and creates no IAM roles. Choose a short unique stack name. Wait for
CREATE_COMPLETE and rule propagation. Use a probe role with the send actions
above, stack description, queue attributes, receive and delete access scoped
to the test resources. Run from the checkout with a clean shell. No GitHub
secret or existing relay output is required.

```sh
aws cloudformation create-stack --region us-east-1 --stack-name mr-probe \
  --template-body file://verification/aws-probe.yml
aws cloudformation wait stack-create-complete --region us-east-1 --stack-name mr-probe
python -m verification.aws_probe --region us-east-1 --account 123456789012 \
  --stack mr-probe --sender dispatch@example.com --confirm-live
```

Replace account and sender. Each invocation permits one standard queue
submission, one FIFO submission, one bus entry and one SES simulator send.
Charges may apply. The command checks the STS account and stack description,
checks for queued messages, uses an in-memory database and polls up to six
times per sink and twelve times for SES. Use a fresh stack per run. Queue
counts are approximate and cannot protect a shared environment.

Expect `passed=true`, three readbacks and one delivered event. On failure
inspect permissions, regional sender identity, rule targets, subscription
and queue depth before starting over. An incomplete probe may already have
sent messages. Its ephemeral database cannot recover delayed feedback.
When finished, remove only the disposable stack and wait for deletion.

```sh
aws cloudformation delete-stack --region us-east-1 --stack-name mr-probe
aws cloudformation wait stack-delete-complete --region us-east-1 --stack-name mr-probe
```

## Manual GitHub Actions run

The [manual probe workflow](../.github/workflows/aws-probe.yml) has no
schedule and runs only on main with the confirmation box selected. It
uses the same disposable stack and sender described above. Create a GitHub
environment named `aws-probe` restricted to main. Configure these values
in that environment, separate from the Postmark sandbox.

| Type | Name | Value |
| --- | --- | --- |
| Variable | PROBE_REGION | Region containing the stack and verified sender |
| Variable | PROBE_ACCOUNT | Twelve-digit AWS account ID |
| Variable | PROBE_STACK | Fresh probe stack name |
| Variable | PROBE_ROLE_ARN | Role restricted to the probe resources |
| Secret | PROBE_SENDER | Verified sender address |

Use GitHub OIDC with audience `sts.amazonaws.com` and subject
`repo:vvangelovski/mailroom:environment:aws-probe` for this repository.
Review the role and environment protections before running. No long-lived
access key is needed. Select **Manual AWS provider probe** in Actions.
A successful run publishes the aggregate probe.json artifact. A skipped
job, a green simulation or a previous Postmark receipt cannot count as a
live pass. Check that three readbacks and one SES delivery were recorded.
The command checks the run marker and the delivery key before deleting a
machine message. Delete the disposable stack after reviewing the result.

## Rehearse a discarded SES reply

The manual workflow now adds `--lose-reply` to the confirmed probe command.
After SES responds, the harness deliberately raises a timeout before the
worker records acceptance. It checks that exactly one SES attempt is held,
then requires authenticated Delivery evidence to resolve that attempt.
Look for `recovered_lost_reply: true` in the successful artifact. This uses
the same single simulator send as the ordinary probe. If the notification
does not arrive, investigate first. Repeating the workflow creates another
real request. Both paths have offline tests. A live result still requires
the dedicated stack and regional sender.
