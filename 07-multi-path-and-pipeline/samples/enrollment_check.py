"""enrollment_check.py - sample for the COMBINED path (code -> database).

The Code Analysis path extracts the course codes and emails from the string
literals below; the Database Search path then checks whether they exist.
"""

REQUIRED_COURSES = ["COMPE475", "CS101", "EE330"]      # EE330 is not in the database
ADVISEES = ["alice@sdsu.edu", "bob@sdsu.edu", "zoe@sdsu.edu"]   # zoe is not a student


def missing_prerequisites(taken):
    return [c for c in REQUIRED_COURSES if c not in taken]


def advisee_count():
    return len(ADVISEES)
