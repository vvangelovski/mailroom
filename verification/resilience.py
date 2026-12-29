"""Crash points run only inside the disposable maintenance subprocess."""

import json
import os
from unittest.mock import patch


def crash(boundary):
    from django.db import connection, transaction

    from mailroom import worker
    from mailroom.models import Attempt

    journal = []
    queries = 0

    def count(execute, sql, params, many, context):
        nonlocal queries
        queries += 1
        return execute(sql, params, many, context)

    def stop(point):
        if boundary == point:
            print(json.dumps({"journal": journal, "queries": queries}), flush=True)
            os._exit(77)

    create = Attempt.objects.create

    def record(**kwargs):
        row = create(**kwargs)
        stop("uncommitted_claim")
        return row

    def send(job):
        stop("claimed")
        journal.append(job.pk)
        stop("accepted")
        if boundary == "reconnect":
            connection.close()

    finish = worker._finish

    def save(*args, **kwargs):
        with transaction.atomic():
            result = finish(*args, **kwargs)
            stop("uncommitted_finish")
        stop("committed_finish")
        stop("reconnect")
        return result

    with (
        connection.execute_wrapper(count),
        patch.object(Attempt.objects, "create", record),
        patch.object(worker, "_finish", save),
    ):
        worker.work(send, limit=1)
