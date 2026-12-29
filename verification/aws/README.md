# AWS sandbox relay

[mailroom-relay.yaml](mailroom-relay.yaml) is a self-contained CloudFormation
template for the [Postmark recovery rehearsal](../RECOVERY.md). Use one stack
per dedicated sandbox. No build, package upload, domain, or AWS credentials in
GitHub are required. Deployment is manual.

## Create the stack

1. Generate two different random values and save them in a password manager.
   Run this command twice in a private terminal, once per parameter.

   ```sh
   python3 -c 'import secrets; print(secrets.token_urlsafe(36))'
   ```

2. In [CloudFormation](https://console.aws.amazon.com/cloudformation/), choose
   a region supporting Lambda Function URLs, for example eu-west-1. Create a
   stack with new resources, choose an existing template and upload
   `mailroom-relay.yaml`. Name it `mailroom-sandbox-relay`.
3. Enter the first value as `PostmarkPassword` and the second as `CallbackKey`.
   Both accept 32–128 letters, digits, underscores or hyphens. These are new
   credentials. Keep your Postmark server token out of this stack.
4. Review and acknowledge IAM resource creation. The Lambda role can only
   read, conditionally update and delete items in this stack's table. The
   public permissions allow invocation through the Function URL. Anyone can
   incur invocation costs by calling that URL. Authentication happens in code.
   Use a sandbox account with billing alerts. No request logging is enabled.
5. After CREATE_COMPLETE, open Outputs. Only the two URLs should be shared.
   NoEcho masks the inputs in CloudFormation. Users with Lambda configuration
   access can read the environment variables. Restrict that access.

## Connect the sandbox

| Destination | Setting | Source |
| --- | --- | --- |
| Postmark sandbox outbound stream | Delivery-only webhook URL | PostmarkDeliveryUrl output |
| Webhook HTTP Basic username | postmark | Literal username |
| Webhook HTTP Basic password | Password field | PostmarkPassword input |
| GitHub provider-sandbox environment secret | VERIFY_CALLBACK_KEY | CallbackKey input |
| GitHub provider-sandbox environment variable | VERIFY_CALLBACK_URL | VerifyCallbackUrl output |

Verify the webhook in Postmark and set the GitHub URL last. Use the origin,
without the delivery path. The runner strips a trailing slash. Keep one active
relay for the sandbox. First [verify the runner without sending](../RECOVERY.md#check-configuration-without-sending). On main choose **Run only Postmark recovery** in Provider verification for
a [single-message check](../RECOVERY.md#recorded-aws-run). Weekly runs include the full suite. Check the postmark-recovery artifact for one
submission, one matching provider message, one receipt and zero operator
decisions. A skipped rehearsal is inconclusive.

## Storage and cleanup

PUT /attempt reserves a single slot for 240 seconds. POST /delivery stores only
the matching delivery fields. Identical replays succeed and conflicting evidence
returns 409. GET /attempt reads the slot consistently. DELETE /attempt clears
only a matching active reservation. The runner requests deletion in cleanup.
The application checks expiration even when DynamoDB TTL deletion is delayed.
Expired evidence may remain physically present for days if cleanup fails.
A replacement reservation removes that evidence atomically. Use synthetic data.

To retire the relay, remove VERIFY_CALLBACK_URL first, let active jobs finish,
remove the webhook and GitHub key, then delete the stack and its disposable table.

## Reproduce the local checks

Start from the Mailroom checkout with the [lab prerequisites](../README.md).
Edit stack.in, handler.py or the shared relay.py, then regenerate the upload.

```sh
python -m pip install -r verification/aws/requirements.txt
python verification/aws/build.py
cfn-lint verification/aws/mailroom-relay.yaml
MAILROOM_AWS=1 sh verification/maintenance.sh ../django-roomkit
```

The tests check the generated file against its sources and execute its inline
Python using Function URL events, Moto DynamoDB and simulated Postmark.
They cover recovery, delayed indexing, missing callbacks, wrong recipients,
duplicate provider effects, cold starts, expiry, conflicts and storage errors.
They do not validate AWS permissions, real HTTP routing or physical TTL deletion.
