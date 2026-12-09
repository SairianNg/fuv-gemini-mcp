"""check: runs the checks the caller wrote. Only when the job was given checks."""
from ..config import MAX_CHECKS
from . import skill


@skill("check", when=lambda job: job.checker is not None)
def check(job, a):
    if job.check_calls >= MAX_CHECKS:
        return {"error": "no check calls left (max %d per job); give your final" % MAX_CHECKS}
    job.check_calls += 1
    return job.checker.run(a.get("name"), job.changes)
