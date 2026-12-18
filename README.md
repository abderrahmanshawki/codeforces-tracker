# Codeforces Tracker

A command-line tool that analyses Codeforces profiles and turns them into a training plan.
Students see their progress and get problems picked for their level, and trainers can check
homework, rank a group and see which topics the whole group needs to practise.

Built to support competitive programming training sessions at a university ACM club.

## Features

**For students**
- **Profile summary**: rank, rating, max rating and number of distinct problems solved
- **Recent activity**: problems solved in the last 7 and 30 days (counted from the *first* accepted solution, so re-submissions don't inflate the numbers)
- **Strongest and weakest topics**: based on the tags of every solved problem
- **Solved by difficulty**: how many problems were solved at each rating level
- **Personal recommendations**: three unsolved problems chosen by a set of training rules (see below)

**For trainers**
- **Homework checker**: shows which student solved which assigned problem
- **Group leaderboard**: ranks students by problems solved this week, then this month, and flags anyone inactive
- **Group weak topics**: the core topics where the most students are still weak, to help plan the next session

## How recommendations are chosen

1. **Pick a topic.** From a list of core training topics, the tool picks the student's weakest topic that they have already started. Once that topic has 10 solved problems, it moves them on to the next topic they haven't started yet, following the order of the training plan.
2. **Pick a difficulty**, based on the student's rating and their experience in that topic:

   | Solved in this topic | Difficulty range |
   |---|---|
   | 0 (new topic) | 300 below their rating, for a gentle start |
   | 1-4 | at their rating |
   | 5 or more | their rating up to 200 above |

   The range never goes below 800 or above 3500.
3. **Pick the problems.** From the unsolved problems in that topic and range, it recommends the ones solved by the most people, since popular problems tend to be clearer and better for practice.

## Example output

```
Group leaderboard (3 students)
#    Student          This week  This month   Total
---------------------------------------------------
1    student_one             12          40     310
2    student_two              7          25     180
3    student_three            0           6      60   inactive this week

Homework check (3 problems)
Student            4A    1A   71A  Total
----------------------------------------
student_one         ✓     ✓     ✓   3/3
student_two         ✓     ✗     ✓   2/3
student_three       ✗     ✗     ✗   0/3
```

## Getting started

**Requirements:** Python 3 and the `requests` library.

```
pip install requests
python stats.py
```

Then choose an option from the menu:

```
1. Student Report
2. Homework Checker
3. Group Leaderboard
4. Group Weak Topics (instructor)
```

**For the trainer options**, create these files next to `stats.py`:
- `students.txt`: one Codeforces handle per line
- `homework.txt`: one problem ID per line, such as `4A` or `1900B`

## Settings

All settings are at the top of `stats.py` and can be changed without touching the logic:

| Setting | Default | Meaning |
|---|---|---|
| `CORE_TOPICS` | 15 topics | topics used for recommendations, in teaching order |
| `MIN_SOLVED` | 10 | solves needed in a topic before moving to a new one |
| `COMFORT_SOLVED` | 5 | solves needed before recommending above the student's rating |
| `NEW_TOPIC_DROP` | 300 | how much easier to start a brand-new topic |
| `STRETCH` | 200 | how far above their rating to go once comfortable |
| `HOW_MANY` | 3 | number of problems to recommend |

## Notes

- Data comes from the public [Codeforces API](https://codeforces.com/apiHelp).
- Codeforces allows one API request every two seconds, so the tool waits between requests. Group features take about two seconds per student.

## Roadmap

- Run the tool on AWS (Lambda and API Gateway) so it can be used from a web link
- Store weekly snapshots to show each student's progress over time
- Refresh the data automatically every day
- A student web page, and a trainer web page behind a login