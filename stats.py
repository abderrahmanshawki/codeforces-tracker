import requests
import time
now = time.time()
week = 7 * 24 * 60 * 60
month = 30 * 24 * 60 * 60
handle = input('Please enter your handle: ').strip()
link = 'https://codeforces.com/api/user.info?handles=' + handle
data = requests.get(link).json()

#Checking the validity of the user
if data["status"] != "OK":
    print("User Not Found!")
    exit()

#Gathering the information of the valid user
user = data["result"][0]
handle = user['handle']
rank = user.get('rank', 'unrated')
rating = user.get('rating', 'unrated')
maxRating = user.get('maxRating', 'unrated')

#Gathering infomation about solved problems of user
newLink = 'https://codeforces.com/api/user.status?handle=' + handle
time.sleep(2)
submissions = requests.get(newLink).json()
solved = set()
last_week = 0
last_month = 0
topics = {}
difficulties = {}
UNRATED = 9999
for sub in reversed(submissions['result']):
    if sub.get('verdict') != 'OK':
        continue
    problem = sub['problem']
    index = problem.get('index')
    contestid = problem.get('contestId')
    problem_id = str(contestid) + index
    if problem_id in solved:
        continue
    solved.add(problem_id)
    if now - sub['creationTimeSeconds'] <= month:
        last_month = last_month + 1
    if now - sub['creationTimeSeconds'] <= week:
        last_week = last_week + 1
    prob_rating = problem.get('rating', UNRATED)
    difficulties[prob_rating] = difficulties.get(prob_rating, 0) + 1
    for tag in problem.get('tags', []):
        topics[tag] = topics.get(tag, 0) + 1
sorted_topics = sorted(topics.items(), key=lambda t : t[1], reverse=True)
numOfProblems = len(solved)
sorted_difficulties = sorted(difficulties.items())
print()
print(f'User: {handle}')
print(f'Rank: {rank}')
print(f'Rating: {rating}')
print(f'Max rating: {maxRating}')
print(f'Problems solved: {numOfProblems}')
print()
print('Recent Activity:')
print(f'Solved Last Month: {last_month}')
print(f'Solved Last Week: {last_week}')
print()
strongest = sorted_topics[:5]
weakest = sorted_topics[5:][-5:]
print('Strongest Topics:')
for tag, count in strongest:
    print(f'{tag}: {count}')
if weakest:
    print()
    print('Weakest Topics:')
    for tag, count in reversed(weakest):
        print(f'{tag}: {count}')
print()
print('Solved by Difficulty:')
for difficulty, count in sorted_difficulties:
    if difficulty != UNRATED:
        print(f'{difficulty}: {count}')
    else:
        print(f'Unrated: {count}')
#Suggesting problems based on weakest topics:
CORE_TOPICS = ['implementation', 'math', 'greedy', 'brute force',
               'constructive algorithms', 'sortings', 'strings',
               'number theory', 'binary search', 'two pointers',
               'dp', 'graphs', 'dfs and similar', 'trees',
               'data structures']
MIN_SOLVED = 10
started = []
not_started = []
for topic in CORE_TOPICS:
    if topics.get(topic, 0) == 0:
        not_started.append(topic)
    else:
        started.append(topic)
weakest_topic = ''
if started:
    weakest_topic = min(started, key=lambda topic : topics.get(topic, 0))
else:
    weakest_topic = not_started[0]

if topics.get(weakest_topic, 0) >= MIN_SOLVED and not_started:
    weakest_topic = not_started[0]

target_topic = weakest_topic
user_rating = user.get('rating', 800)
minDif = max(user_rating, 800)       # at least 800
minDif = min(minDif, 3300)           # at most 3300
minDif = minDif // 100 * 100         # round down to nearest 100
maxDif = minDif + 200
time.sleep(2)
target_topic_problems = requests.get('https://codeforces.com/api/problemset.problems', params={'tags': target_topic}).json()
candidate_problems = target_topic_problems['result']['problemStatistics']
solved_counts = {}
for stat in candidate_problems:
    stat_id = str(stat.get('contestId')) + stat['index']
    solved_counts[stat_id] = stat['solvedCount']
candidates = []
for cand in target_topic_problems['result']['problems']:
    cand_rating = cand.get('rating')
    if cand_rating is None:
        continue                          # no difficulty → skip
    if not (minDif <= cand_rating <= maxDif):
        continue                          # outside the range → skip
    cand_id = str(cand.get('contestId')) + cand['index']
    if cand_id in solved:
        continue                          # already solved → skip
    count = solved_counts.get(cand_id, 0)
    candidates.append((cand, count))
sorted_solves = sorted(candidates, key=lambda t : t[1], reverse = True)
print()
print(f'Recommended problems ({target_topic}, {minDif}-{maxDif}):')

if not sorted_solves:
    print('No problems found for this topic right now.')

for cand, count in sorted_solves[:3]:
    cand_id = str(cand.get('contestId')) + cand['index']
    cand_link = f"https://codeforces.com/problemset/problem/{cand.get('contestId')}/{cand['index']}"
    print(f"{cand['name']} ({cand_id})")
    print(f"  {cand_link}")

