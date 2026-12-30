"""Small, parameterized SQLite/PostgreSQL writes inside the caller's transaction."""

from django.db import connection
from django.utils import timezone

from .models import Plan, Window


def _params(model, **values):
    return [
        model._meta.get_field(name).get_db_prep_save(value, connection)
        for name, value in values.items()
    ]


def plan_once(tenant, source, event_id, fingerprint):
    identity = {"tenant": tenant, "source": source, "event_id": event_id}
    if (
        connection.vendor not in ("sqlite", "postgresql")
        or not connection.features.can_return_columns_from_insert
    ):
        return Plan.objects.get_or_create(
            **identity, defaults={"fingerprint": fingerprint}
        )
    created = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO mailroom_plan (tenant,source,event_id,fingerprint,created)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (tenant,source,event_id) DO NOTHING RETURNING id""",
            _params(Plan, **identity, fingerprint=fingerprint, created=created),
        )
        row = cursor.fetchone()
    if row is None:
        return Plan.objects.get(**identity), False
    return Plan.from_db(
        connection.alias,
        ["id", "tenant", "source", "event_id", "fingerprint", "created"],
        [row[0], tenant, source, event_id, fingerprint, created],
    ), True


def reserve(job, now, available):
    if connection.vendor not in ("sqlite", "postgresql"):
        return None
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO mailroom_window (tenant,account,owner,available,used,failures)
               VALUES (%s,%s,%s,%s,0,0)
               ON CONFLICT (tenant,account) DO UPDATE
               SET owner=excluded.owner,available=excluded.available
               WHERE mailroom_window.owner IS NULL AND mailroom_window.available<=%s""",
            [
                *_params(
                    Window,
                    tenant=job.plan.tenant,
                    account=job.account,
                    owner=job.lease,
                    available=available,
                ),
                *_params(Window, available=now),
            ],
        )
        return cursor.rowcount == 1


def accept(job, now):
    """Fence completion on the delivery lease before recording any evidence."""
    from .models import Attempt, Delivery

    due, token = _params(Delivery, due=now, lease=job.lease)
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute(
                """WITH claimed AS (
                UPDATE mailroom_delivery SET state='accepted',lease=NULL,due=%s
                WHERE id=%s AND state='sending' AND lease=%s RETURNING id
            ), released AS (
                UPDATE mailroom_window SET owner=NULL, failures=0
                WHERE owner=%s AND EXISTS (SELECT 1 FROM claimed)
            ), recorded AS (
                UPDATE mailroom_attempt SET outcome='accepted',finished=%s,diagnostic=''
                WHERE token=%s AND delivery_id IN (SELECT id FROM claimed)
                RETURNING id
            ) SELECT EXISTS (SELECT 1 FROM claimed), EXISTS (SELECT 1 FROM recorded)""",
                [due, job.pk, token, token, now, token],
            )
            changed, recorded = cursor.fetchone()
        else:
            cursor.execute(
                """UPDATE mailroom_delivery SET state='accepted',lease=NULL,due=%s
                WHERE id=%s AND state='sending' AND lease=%s""",
                [due, job.pk, token],
            )
            changed = cursor.rowcount
            if not changed:
                return "lost"
            cursor.execute(
                "UPDATE mailroom_window SET owner=NULL,failures=0 WHERE owner=%s",
                [token],
            )
            cursor.execute(
                """UPDATE mailroom_attempt SET outcome='accepted',finished=%s,diagnostic=''
                WHERE token=%s AND delivery_id=%s""",
                [due, token, job.pk],
            )
            recorded = cursor.rowcount
        if changed and not recorded:
            raise Attempt.DoesNotExist
        return "accepted" if changed else "lost"


def sqlite_candidate(now, registered, tenant, delivery_id):
    """One indexed read. SQLite has a single worker and no row locks."""
    from .models import Delivery

    (stamp,) = _params(Delivery, due=now)
    sql = """SELECT d.*, p.tenant AS mr_tenant, p.source AS mr_source,
           p.event_id AS mr_event, p.fingerprint AS mr_fingerprint
           FROM mailroom_delivery d"""
    if delivery_id is None:
        # Avoid sorting every ready row when the planner chooses MULTI-INDEX OR.
        sql += " INDEXED BY mr_pending_due_id"
    sql += """ JOIN mailroom_plan p ON p.id=d.plan_id
           WHERE d.state IN ('ready','retry') AND
             (d.expires_at<=%s OR (d.due<=%s AND (d.not_before IS NULL OR d.not_before<=%s)"""
    params = [stamp, stamp, stamp]
    if registered and delivery_id is None:
        sql += """ AND NOT EXISTS (SELECT 1 FROM mailroom_window w
              WHERE w.tenant=p.tenant AND w.account=d.account
              AND (w.owner IS NOT NULL OR w.available>%s))"""
        params.append(stamp)
    sql += "))"
    if tenant is not None:
        sql += " AND p.tenant=%s"
        params.append(tenant)
    if delivery_id is not None:
        sql += " AND d.id=%s"
        params.append(delivery_id)
    sql += " ORDER BY d.due,d.id LIMIT 1"
    job = next(iter(Delivery.objects.raw(sql, params)), None)
    if job is not None:
        job.plan = Plan.from_db(
            connection.alias,
            ["id", "tenant", "source", "event_id", "fingerprint"],
            [
                job.plan_id,
                job.mr_tenant,
                job.mr_source,
                job.mr_event,
                job.mr_fingerprint,
            ],
        )
    return job
