"""Background worker: runs queued jobs one at a time per user, and queues the daily automatic run.

It runs as a thread inside the web app (simple hosting), or alone with:  python worker.py
Jobs are claimed with an atomic UPDATE, so two workers never run the same job.
"""
import json
import threading
import time
import traceback

from sqlalchemy import update

from models import Job, User, db, utcnow

_started = False


def queue_job(user_id, kind, params=None):
    job = Job(user_id=user_id, kind=kind, params=json.dumps(params or {}))
    db.session.add(job)
    db.session.commit()
    return job


def user_busy(user_id):
    return Job.query.filter(Job.user_id == user_id, Job.status.in_(("queued", "running"))).count() > 0


def _claim_next():
    running_users = [j.user_id for j in Job.query.filter_by(status="running")]
    q = Job.query.filter_by(status="queued")
    if running_users:
        q = q.filter(Job.user_id.notin_(running_users))
    for job in q.order_by(Job.id).limit(10):
        res = db.session.execute(update(Job).where(Job.id == job.id, Job.status == "queued")
                                 .values(status="running", started_at=utcnow()))
        db.session.commit()
        if res.rowcount == 1:
            db.session.refresh(job)
            return job
    return None


def _schedule_daily():
    now = utcnow()
    for user in User.query.filter_by(auto_run=True, email_verified=True):
        if user.auto_hour == now.hour and user.last_auto_run != now.date():
            user.last_auto_run = now.date()
            db.session.commit()
            queue_job(user.id, "followup", {"auto": True})
            queue_job(user.id, "send", {"auto": True})


def friendly_error(ex):
    """Turn library errors into a sentence a user can act on."""
    import requests
    if isinstance(ex, requests.exceptions.Timeout):
        return "A website took too long to answer. Please try again in a few minutes."
    if isinstance(ex, requests.exceptions.ConnectionError):
        host = getattr(getattr(ex, "request", None), "url", "") or ""
        host = host.split("/")[2] if host.count("/") >= 2 else "an outside service"
        return f"Could not connect to {host}. Check the internet connection and try again in a few minutes."
    if isinstance(ex, requests.exceptions.HTTPError):
        return f"An outside service returned an error ({ex.response.status_code if ex.response is not None else 'unknown'}). Please try again later."
    return str(ex) or ex.__class__.__name__


def run_once(app):
    from engine import Cancelled, run_job
    with app.app_context():
        _schedule_daily()
        job = _claim_next()
        if not job:
            return False
        user = db.session.get(User, job.user_id)
        try:
            job.summary = run_job(job, user, app.config["MAX_DAILY_LIMIT"])[:300]
            job.status = "done"
        except Cancelled:
            db.session.rollback()
            job.status, job.summary = "cancelled", "Stopped by you."
        except Exception as ex:
            db.session.rollback()
            app.logger.error("job %s failed: %s", job.id, traceback.format_exc())
            msg = friendly_error(ex)
            job.status, job.summary = "failed", msg[:300]
            job.log = (job.log or "") + f"Error: {msg}\n"
        job.finished_at = utcnow()
        db.session.commit()
        db.session.remove()
        return True


def loop(app):
    with app.app_context():  # jobs interrupted by a restart cannot continue safely
        for job in Job.query.filter_by(status="running"):
            job.status, job.summary, job.finished_at = "failed", "Interrupted by a server restart.", utcnow()
        db.session.commit()
        db.session.remove()
    while True:
        try:
            if not run_once(app):
                time.sleep(3)
        except Exception:
            app.logger.error("worker error: %s", traceback.format_exc())
            time.sleep(10)


def start_in_thread(app):
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=loop, args=(app,), daemon=True, name="lead-worker").start()


if __name__ == "__main__":
    import os
    os.environ["CREATE_APP"] = "0"
    from app import create_app
    loop(create_app(start_worker=False))
