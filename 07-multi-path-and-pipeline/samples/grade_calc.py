"""grade_calc.py - sample input for the Korra Code Analysis path (Project 14).

Converts numeric scores to letter grades and computes a GPA.
"""
import statistics

POINTS = {"A": 4.0, "A-": 3.7, "B+": 3.3, "B": 3.0, "B-": 2.7, "C": 2.0, "F": 0.0}


def letter_grade(score):
    # one branch per grade band
    if score < 0 or score > 100:
        raise ValueError("score must be 0-100")
    if score >= 93:
        return "A"
    elif score >= 90:
        return "A-"
    elif score >= 87:
        return "B+"
    elif score >= 83:
        return "B"
    elif score >= 80:
        return "B-"
    elif score >= 70:
        return "C"
    return "F"


def gpa(letters):
    if not letters:
        return 0.0
    return round(statistics.mean(POINTS[g] for g in letters), 2)


def summarize(scores):
    letters = [letter_grade(s) for s in scores if s is not None]
    return {"letters": letters, "gpa": gpa(letters)}


if __name__ == "__main__":
    print(summarize([95, 88, 72, 91]))
