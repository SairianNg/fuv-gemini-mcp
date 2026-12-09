"""Skills: what Gemini can call inside a job. One file per skill group.

Each skill registers itself with @skill(name, when=...). `when(job)` says whether this job has it
switched on (web, write, checks); the job's tool router (tools._Tools.run) looks the name Gemini
wrote up in SKILLS and refuses it if it is missing or switched off.
"""
SKILLS = {}


def skill(name, when=lambda job: True):
    def register(fn):
        SKILLS[name] = (fn, when)
        return fn
    return register


from . import files, web, edit, check, html  # noqa: E402  (each registers its skills)
