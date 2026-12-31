# Codeforces Tracker
 
A tool that analyses Codeforces profiles and turns them into a training plan.
It runs as a web page backed by a serverless API on AWS, and as a command-line program.
 
**Try it:** https://d2f0139zysfl7i.cloudfront.net
 
Students see their progress and get problems picked for their level, and trainers can check
homework, rank a group and see which topics the whole group needs to practise.
 
Built for a university ACM club's training sessions. Several clubs can share one site, each with its own students, homework, leaderboard and keys.
 
## Features
 
**For students**
- **Profile summary**: rank, rating, max rating and number of distinct problems solved
- **Recent activity**: problems solved in the last 7 and 30 days (counted from the *first* accepted solution, so re-submissions don't inflate the numbers)
- **Strongest and weakest topics**: based on the tags of every solved problem
- **Solved by difficulty**: how many problems were solved at each rating level
- **Personal recommendations**: three unsolved problems chosen by a set of training rules (see below)
 
**For trainers**
- **Homework**: assign problems once, students see them with links on their report, and one click shows who solved what
- **Group leaderboard**: ranks students by problems solved this week, then this month, and flags anyone inactive
- **Group weak topics**: the core topics where the most students are still weak, to help plan the next session
 
## Running on AWS
 
```
Browser ──> CloudFront ──> S3 (index.html)
   │
   └─────> API Gateway ──┐
                         ├──> Lambda (Python) ──> Codeforces API
Every night: EventBridge ┘         │
             Scheduler             v
                                DynamoDB
                     (snapshots, clubs, homework)
```
 
- **S3 and CloudFront** store the web page and serve it over HTTPS. The bucket itself is private.
- **Lambda** runs `lambda_function.py` only when it is needed, so there is no server to manage.
- **API Gateway** gives it a web address and limits how many requests are accepted per second.
- **DynamoDB** stores one snapshot per student per day (partition key `handle`, sort key `date`), which makes progress over time possible. It also holds the clubs, with their student lists and assigned homework.
- **EventBridge Scheduler** refreshes every student's snapshot each night.
 
**Who can do what**
 
| Action | Who |
|---|---|
| `student` (public Codeforces results), `progress` | everyone |
| `leaderboard` | that club's students and trainers |
| homework on a report | only the student it belongs to |
| `clubs` (names only) | everyone |
| `join` | students with that club's code |
| `assign_homework`, `remove_homework`, `homework` (check who solved it) | trainers with that club's key |
| `add_students`, `remove_student`, `group_topics` | trainers with that club's key |
| `create_club`, `change_club`, `remove_club` | the site owner with the admin key |
 
Reading works from a link, for example `?handle=tourist`. Anything that changes saved data must be sent as POST.
 
**Design choices**
- Reports, the leaderboard and the trainer tools reuse saved results up to 25 hours old. Codeforces allows one request every two seconds, so fetching a whole group live would pass API Gateway's 30-second limit.
- If some students have nothing saved yet, the API fetches as many as it can in 18 seconds and reports how many are still waiting. The next request continues from there.
- The homework checker looks again at students who are missing a problem if their data is over 10 minutes old.
- If Codeforces is down, students see their last saved report.
- Every request for trainer tools is checked against the key of the club it asks for, so one club's trainers can't read or change another club.
- Joining with the club code gives the student's browser a private pass. The leaderboard and the student's homework need that pass, so typing someone's username shows only their public Codeforces results. Removing a student cancels their pass.
- The admin key is a Lambda environment variable, and the site owner chooses each club's keys, which are kept in DynamoDB. The page sends keys in the request body so they stay out of the address.
- The nightly update runs in several short turns. Each turn skips students who are already done, so it isn't limited by Lambda's time limit.
- The function's role can only use its own DynamoDB table.
- The update can only be started by the timer, not from the web.
- If DynamoDB is unavailable, reports still work and the error is logged.
 
**To deploy your own copy:** create a DynamoDB table named `codeforces-snapshots` with the keys above, and a Python Lambda function with permission for `dynamodb:PutItem`, `dynamodb:Query` and `dynamodb:DeleteItem` on it. The code uses the `eu-north-1` region. Set the environment variable `ADMIN_KEY`, then add an API Gateway trigger and a schedule that runs every 15 minutes from 02:00 to 04:45 with the payload `{"action": "daily_update"}`. Put your API address at the top of the script in `index.html`, upload that file to S3, serve it with CloudFront, and allow its address in the API's CORS settings. Open the page with `?admin` at the end to create clubs.
 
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
 
## Running on your computer
 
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
 
- Separate accounts for each trainer
 