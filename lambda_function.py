import base64
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
 
import boto3                     # Amazon's own library, already installed in Lambda
from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError
 
# ---------------------------------------------------------------
# Settings
# ---------------------------------------------------------------
API_URL = 'https://codeforces.com/api/'
WEEK = 7 * 24 * 60 * 60          # seconds in a week
MONTH = 30 * 24 * 60 * 60        # seconds in 30 days
UNRATED = 9999                   # stand-in rating for problems with no difficulty
MIN_SOLVED = 10                  # solves needed in a topic before moving to a new one
WAIT_SECONDS = 2                 # pause between Codeforces requests (rate limit)
MAX_TRIES = 3                    # tries when Codeforces says we are asking too fast
HOW_MANY = 3                     # how many problems to recommend
NEW_TOPIC_DROP = 300             # how much easier to start a brand-new topic
COMFORT_SOLVED = 5               # solves in a topic before going above the user's rating
STRETCH = 200                    # how far above their rating once comfortable
CORE_TOPICS = ['implementation', 'math', 'greedy', 'brute force',
               'constructive algorithms', 'sortings', 'strings',
               'number theory', 'binary search', 'two pointers',
               'dp', 'graphs', 'dfs and similar', 'trees',
               'data structures']
TRAINER_ACTIONS = ['homework', 'group_topics', 'trainer_home', 'add_students', 'remove_student',
                   'assign_homework', 'remove_homework']
CHANGE_ACTIONS = ['join', 'add_students', 'remove_student',    # these change something that is saved
                  'assign_homework', 'remove_homework']
 
TABLE_NAME = 'codeforces-snapshots'
JORDAN_TIME = timezone(timedelta(hours=3))
MAX_AGE = 25 * 60 * 60           # reuse saved results for up to 25 hours (a day + a little extra)
REFRESH_AGE = 5 * 60             # the Refresh button fetches again only after 5 minutes
DAILY_AGE = 60 * 60              # the daily update skips students updated in the last hour
HOMEWORK_AGE = 10 * 60           # homework looks again if a problem is missing after 10 minutes
WEB_SECONDS = 18                 # stop asking Codeforces after this, so the link can answer in time
MAX_STUDENTS = 200               # the nightly update needs about 5 seconds per student
STUDENT_LIST = '#students'       # where the lists are kept in the table ('#' can't be in a username)
HOMEWORK_LIST = '#homework'
MAX_HOMEWORK = 50                # how many homeworks can be saved at once
MAX_PROBLEMS = 20                # how many problems one homework can have
HISTORY_DAYS = 90                # how many saved days the progress report shows
 
table = boto3.resource('dynamodb', region_name='eu-north-1').Table(TABLE_NAME)
topic_cache = {}                 # problem lists already downloaded, so we don't ask again
problem_names = {}               # every Codeforces problem: ID -> its name and difficulty
last_request_time = 0            # when the last Codeforces request finished
 
 
# ---------------------------------------------------------------
# Talking to Codeforces
# ---------------------------------------------------------------
def fetch_once(method, params):
    """One request to Codeforces. Returns its whole reply, or {} if there was no usable reply."""
    global last_request_time
    wait = WAIT_SECONDS - (time.time() - last_request_time)
    if wait > 0:
        time.sleep(wait)                         # only wait for what's left of the 2 seconds
 
    url = API_URL + method + '?' + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={'User-Agent': 'codeforces-tracker'})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        # Codeforces answers "user not found" with an error code, but still sends JSON
        try:
            return json.loads(error.read().decode())
        except ValueError:
            return {}
    except (urllib.error.URLError, TimeoutError, ValueError):
        return {}                                # no internet, timeout, or a broken reply
    finally:
        last_request_time = time.time()
 
 
def ask(method, params):
    """Like fetch_once, but tries again when Codeforces says we are asking too fast."""
    for attempt in range(MAX_TRIES):
        data = fetch_once(method, params)
        if 'limit exceeded' not in data.get('comment', '').lower():
            break
    return data
 
 
def fetch(method, params):
    """Ask Codeforces for data. Returns the 'result' part, or None if anything failed."""
    data = ask(method, params)
    return data['result'] if data.get('status') == 'OK' else None
 
 
def find_users(handles):
    """Checks many usernames with one request. Returns (real usernames, not found)."""
    left = list(handles)
    not_found = []
    while left:
        data = ask('user.info', {'handles': ';'.join(left)})
        if data.get('status') == 'OK':
            return [user['handle'] for user in data['result']], not_found
        # Codeforces names one wrong username at a time -> take it out and ask again
        wrong = re.search(r'handle (\S+) not found', data.get('comment', ''))
        known = [h for h in left if wrong and h.lower() == wrong.group(1).lower()]
        if not known:
            return None, []                      # Codeforces could not be reached
        not_found += known
        left = [h for h in left if h not in known]
    return [], not_found
 
 
def make_problem_id(problem):
    """Turn a problem (or a problem statistic) into an ID like '1900A'."""
    return str(problem.get('contestId')) + problem.get('index', '')
 
 
def make_problem_link(problem):
    return f"https://codeforces.com/problemset/problem/{problem.get('contestId')}/{problem.get('index', '')}"
 
 
# ---------------------------------------------------------------
# Getting and analysing a user's data
# ---------------------------------------------------------------
def get_user_info(handle):
    """Returns the user's info map, or None if the user doesn't exist."""
    result = fetch('user.info', {'handles': handle})
    if result is None:
        return None
    return result[0]
 
 
def analyze_submissions(handle):
    """Goes through all submissions and returns the user's solving stats, or None on failure."""
    submissions = fetch('user.status', {'handle': handle})
    if submissions is None:
        return None
 
    now = time.time()
    solved = set()
    topics = {}
    difficulties = {}
    last_week = 0
    last_month = 0
 
    for sub in reversed(submissions):            # oldest first -> first solve time is kept
        if sub.get('verdict') != 'OK':
            continue
        problem = sub['problem']
        problem_id = make_problem_id(problem)
        if problem_id in solved:
            continue
        solved.add(problem_id)
 
        if now - sub['creationTimeSeconds'] <= MONTH:
            last_month += 1
        if now - sub['creationTimeSeconds'] <= WEEK:
            last_week += 1
 
        prob_rating = problem.get('rating', UNRATED)
        difficulties[prob_rating] = difficulties.get(prob_rating, 0) + 1
        for tag in problem.get('tags', []):
            topics[tag] = topics.get(tag, 0) + 1
 
    return solved, topics, difficulties, last_week, last_month
 
 
# ---------------------------------------------------------------
# Saving and loading results (DynamoDB)
# ---------------------------------------------------------------
def save_snapshot(handle, stats, rating=None, report=None):
    """Saves today's numbers for one student. A second save on the same day replaces the first."""
    solved, topics, difficulties, last_week, last_month = stats
    snapshot = {
        'handle': handle.lower(),                # 'Tourist' and 'tourist' are the same user
        'date': datetime.now(JORDAN_TIME).strftime('%Y-%m-%d'),
        'saved_at': int(time.time()),
        'total': len(solved),
        'this_week': last_week,
        'this_month': last_month,
        'topics': topics,
        'solved': ' '.join(sorted(solved)),      # for the homework checker
    }
    if rating is not None:
        snapshot['rating'] = rating
    if report is not None:
        snapshot['report'] = json.dumps(report)  # the whole report, ready to send again
    try:
        table.put_item(Item=snapshot)
    except (ClientError, BotoCoreError) as error:
        print('Could not save snapshot:', error)  # shows up in the function's logs
    return snapshot
 
 
def load_snapshots(handle, how_many):
    """The newest saved days for one student, newest first. Empty list if there are none."""
    try:
        result = table.query(KeyConditionExpression=Key('handle').eq(handle.lower()),
                             ScanIndexForward=False, Limit=how_many)
    except (ClientError, BotoCoreError) as error:
        print('Could not load snapshots:', error)
        return []
    snapshots = result['Items']
    for snapshot in snapshots:                   # DynamoDB returns its own number type -> make them int
        for field in ('saved_at', 'total', 'this_week', 'this_month', 'rating'):
            if field in snapshot:
                snapshot[field] = int(snapshot[field])
        snapshot['topics'] = {tag: int(count) for tag, count in snapshot['topics'].items()}
    return snapshots
 
 
def is_fresh(snapshot, max_age):
    return time.time() - snapshot['saved_at'] <= max_age
 
 
def homework_done(snapshot, problems):
    return set(problems) <= set(snapshot.get('solved', '').split())
 
 
def get_group_snapshots(handles, problems=()):
    """Saved results for every student. Returns (handle -> snapshot, not found, still to load).
 
    Students with nothing fresh saved are fetched from Codeforces while there is time left.
    With `problems`, students who haven't solved them all are checked again too.
    """
    started = time.time()
    group = {}
    to_fetch = []
    for handle in handles:
        saved = load_snapshots(handle, 1)
        if saved:
            group[handle] = saved[0]
        fresh = saved and is_fresh(saved[0], MAX_AGE)
        if fresh and problems and not homework_done(saved[0], problems):
            fresh = 'solved' in saved[0] and is_fresh(saved[0], HOMEWORK_AGE)
        if not fresh:
            to_fetch.append(handle)
 
    # Longest waiting first, so everyone gets a turn if this is run again
    to_fetch.sort(key=lambda handle: group[handle]['saved_at'] if handle in group else 0)
    not_found = []
    waiting = []
    for handle in to_fetch:
        if time.time() - started > WEB_SECONDS:
            waiting.append(handle)
            continue
        snapshot, report = make_snapshot(handle)
        if snapshot:
            group[handle] = snapshot
        elif handle not in group:
            not_found.append(handle)
    return group, not_found, waiting
 
 
# ---------------------------------------------------------------
# The student list (kept in the same table)
# ---------------------------------------------------------------
def get_students():
    """Everyone on the list, as usernames in alphabetical order."""
    students = [item['name'] for item in read_list(STUDENT_LIST)]
    if not students:                             # first time: copy the old STUDENTS setting
        students = split_list(os.environ.get('STUDENTS'))
        for name in students:
            add_student(name)
    return sorted(students, key=str.lower)
 
 
def read_list(list_name):
    try:
        return table.query(KeyConditionExpression=Key('handle').eq(list_name))['Items']
    except (ClientError, BotoCoreError) as error:
        print('Could not load', list_name, error)
        return []
 
 
def add_student(name):
    table.put_item(Item={'handle': STUDENT_LIST, 'date': name.lower(), 'name': name})
 
 
def remove_student(name):
    table.delete_item(Key={'handle': STUDENT_LIST, 'date': name.lower()})
 
 
def is_student(name):
    return name.lower() in [student.lower() for student in get_students()]
 
 
# ---------------------------------------------------------------
# Assigned homework (kept in the same table)
# ---------------------------------------------------------------
def get_homework():
    """Every assigned homework, newest first."""
    homework = []
    for item in read_list(HOMEWORK_LIST):
        homework.append({'id': item['date'], 'title': item['title'], 'due': item['due'],
                         'problems': json.loads(item['problems'])})
    return sorted(homework, key=lambda h: h['id'], reverse=True)
 
 
def get_student_homework(handle):
    """The homework with a solved mark on each problem, using the student's saved results."""
    saved = load_snapshots(handle, 1)
    solved = saved[0].get('solved', '').split() if saved else []
    homework = get_homework()
    for item in homework:
        for problem in item['problems']:
            problem['solved'] = problem['id'] in solved
    return homework
 
 
def read_problem_ids(text):
    """'4a, https://codeforces.com/contest/71/problem/A' -> ['4A', '71A']"""
    ids = []
    for word in re.split(r'[\s,;]+', text or ''):
        link = re.search(r'(?:problemset/problem/(\d+)/(\w+)|contest/(\d+)/problem/(\w+))', word)
        if link:
            word = ''.join(part for part in link.groups() if part)
        if word and word.upper() not in ids:
            ids.append(word.upper())
    return ids
 
 
def look_up_problems(ids):
    """Finds the names of the problems. Returns (problems, not found), or (None, []) on failure."""
    if not all(problem_id in problem_names for problem_id in ids):
        result = fetch('problemset.problems', {})    # the list of every problem
        if result is None:
            return None, []
        for problem in result['problems']:
            problem_names[make_problem_id(problem)] = {
                'name': problem['name'], 'rating': problem.get('rating'), 'link': make_problem_link(problem)}
    found = [{'id': problem_id, **problem_names[problem_id]} for problem_id in ids if problem_id in problem_names]
    return found, [problem_id for problem_id in ids if problem_id not in problem_names]
 
 
# ---------------------------------------------------------------
# Recommendations
# ---------------------------------------------------------------
def pick_target_topic(topics):
    """Weakest started core topic, or the next new one once the weakest has MIN_SOLVED solves."""
    started = []
    not_started = []
    for topic in CORE_TOPICS:
        if topics.get(topic, 0) == 0:
            not_started.append(topic)
        else:
            started.append(topic)
 
    if started:
        target = min(started, key=lambda topic: topics.get(topic, 0))
    else:
        target = not_started[0]                  # complete beginner
 
    if topics.get(target, 0) >= MIN_SOLVED and not_started:
        target = not_started[0]                  # ready for a new topic
    return target
 
 
def get_difficulty_range(user_rating, solved_in_topic):
    """Range of problem difficulties to recommend, based on rating and topic experience."""
    base = max(user_rating, 800)                 # at least 800
    base = min(base, 3300)                       # at most 3300
    base = base // 100 * 100                     # round down to nearest 100
 
    if solved_in_topic == 0:                     # brand new topic -> easier
        min_dif = max(base - NEW_TOPIC_DROP, 800)
        max_dif = min_dif + 200
    elif solved_in_topic < COMFORT_SOLVED:       # just started -> at their level
        min_dif = base
        max_dif = base
    else:                                        # comfortable -> stretch above
        min_dif = base
        max_dif = base + STRETCH
    return min_dif, max_dif
 
 
def recommend_problems(topic, min_dif, max_dif, solved):
    """Most-solved unsolved problems in the topic and range, or None if the request failed."""
    if topic not in topic_cache:
        result = fetch('problemset.problems', {'tags': topic})
        if result is None:
            return None
        topic_cache[topic] = result
    result = topic_cache[topic]
 
    solved_counts = {}
    for stat in result['problemStatistics']:
        solved_counts[make_problem_id(stat)] = stat['solvedCount']
 
    candidates = []
    for cand in result['problems']:
        cand_rating = cand.get('rating')
        if cand_rating is None:
            continue                             # no difficulty -> skip
        if not (min_dif <= cand_rating <= max_dif):
            continue                             # outside the range -> skip
        cand_id = make_problem_id(cand)
        if cand_id in solved:
            continue                             # already solved -> skip
        candidates.append((cand, solved_counts.get(cand_id, 0)))
 
    candidates = sorted(candidates, key=lambda c: c[1], reverse=True)
    return candidates[:HOW_MANY]
 
 
# ---------------------------------------------------------------
# Building the answers (these replace the print functions)
# ---------------------------------------------------------------
def build_student_report(handle, max_age):
    """The saved report if it is fresh enough, otherwise a new one. None if the user wasn't found."""
    saved = load_snapshots(handle, 1)
    saved_report = None
    if saved and 'report' in saved[0]:
        saved_report = json.loads(saved[0]['report'])
        if is_fresh(saved[0], max_age):
            return saved_report                  # fast: no Codeforces request
    snapshot, report = make_snapshot(handle)
    return report or saved_report                # an old report is better than none
 
 
def make_snapshot(handle):
    """Gets new data from Codeforces and saves it. Returns (snapshot, report), or (None, None)."""
    user = get_user_info(handle)
    if user is None:
        return None, None
    stats = analyze_submissions(user['handle'])
    if stats is None:
        return None, None
    solved, topics, difficulties, last_week, last_month = stats
 
    sorted_topics = sorted(topics.items(), key=lambda t: t[1], reverse=True)
    strongest = sorted_topics[:5]
    weakest = list(reversed(sorted_topics[5:][-5:]))
 
    by_difficulty = []
    for difficulty, count in sorted(difficulties.items()):
        if difficulty == UNRATED:
            by_difficulty.append({'difficulty': 'unrated', 'count': count})
        else:
            by_difficulty.append({'difficulty': difficulty, 'count': count})
 
    target_topic = pick_target_topic(topics)
    min_dif, max_dif = get_difficulty_range(user.get('rating', 800), topics.get(target_topic, 0))
    recommendations = recommend_problems(target_topic, min_dif, max_dif, solved)
    problems = []
    for cand, count in recommendations or []:
        problems.append({
            'id': make_problem_id(cand),
            'name': cand['name'],
            'rating': cand.get('rating'),
            'solved_by': count,
            'link': make_problem_link(cand),
        })
 
    report = {
        'handle': user['handle'],
        'updated': datetime.now(JORDAN_TIME).strftime('%Y-%m-%d %H:%M'),
        'rank': user.get('rank', 'unrated'),
        'rating': user.get('rating', 'unrated'),
        'max_rating': user.get('maxRating', 'unrated'),
        'problems_solved': len(solved),
        'solved_last_week': last_week,
        'solved_last_month': last_month,
        'strongest_topics': [{'topic': tag, 'count': count} for tag, count in strongest],
        'weakest_topics': [{'topic': tag, 'count': count} for tag, count in weakest],
        'solved_by_difficulty': by_difficulty,
        'recommendations': {
            'topic': target_topic,
            'min_difficulty': min_dif,
            'max_difficulty': max_dif,
            'problems': problems,
            'could_not_reach_codeforces': recommendations is None,
        },
    }
    # A report without recommendations isn't kept, so the next visit tries again
    keep = report if recommendations is not None else None
    return save_snapshot(user['handle'], stats, user.get('rating'), keep), report
 
 
def show_time(snapshot):
    return datetime.fromtimestamp(snapshot['saved_at'], JORDAN_TIME).strftime('%Y-%m-%d %H:%M')
 
 
def build_homework(handles, problems):
    """Which student solved which homework problem."""
    problems = [p.upper() for p in problems]
    group, not_found, waiting = get_group_snapshots(handles, problems)
    students = []
    for handle, snapshot in group.items():
        solved = snapshot.get('solved', '').split()
        done = {problem: problem in solved for problem in problems}
        students.append({'handle': handle, 'solved': done, 'total': sum(done.values()),
                         'updated': show_time(snapshot)})
    students.sort(key=lambda s: (-s['total'], s['handle'].lower()))
    return {'problems': problems, 'students': students, 'not_found': not_found, 'waiting': waiting}
 
 
def build_leaderboard(handles):
    """Students ranked by problems solved this week, then this month, then in total."""
    rows = []
    group, not_found, waiting = get_group_snapshots(handles)
    for handle, snapshot in group.items():
        rows.append({'handle': handle, 'this_week': snapshot['this_week'],
                     'this_month': snapshot['this_month'], 'total': snapshot['total'],
                     'inactive_this_week': snapshot['this_week'] == 0,
                     'updated': show_time(snapshot)})
    rows = sorted(rows, key=lambda r: (r['this_week'], r['this_month'], r['total']), reverse=True)
    for rank, row in enumerate(rows, start=1):
        row['rank'] = rank
    return {'leaderboard': rows, 'not_found': not_found, 'waiting': waiting}
 
 
def build_group_topics(handles, how_many=5):
    """The core topics where the most students are weak."""
    group, not_found, waiting = get_group_snapshots(handles)
    found = list(group.values())
    rows = []
    for topic in CORE_TOPICS:
        weak_count = 0
        total_solved = 0
        for snapshot in found:
            solved_here = snapshot['topics'].get(topic, 0)
            total_solved += solved_here
            if solved_here < MIN_SOLVED:
                weak_count += 1
        average = total_solved / len(found) if found else 0
        rows.append({'topic': topic, 'weak_students': weak_count, 'average_solved': round(average, 1)})
    # most weak students first; ties -> lower average first
    rows = sorted(rows, key=lambda r: (r['weak_students'], -r['average_solved']), reverse=True)
    return {'students_found': len(found), 'weak_topics': rows[:how_many],
            'not_found': not_found, 'waiting': waiting}
 
 
def build_progress(handle):
    """One student's saved days, oldest first, and how much changed. None if nothing is saved."""
    snapshots = load_snapshots(handle, HISTORY_DAYS)
    if not snapshots:
        return None
    snapshots.reverse()                          # oldest first
    days = []
    for snapshot in snapshots:
        days.append({'date': snapshot['date'], 'total': snapshot['total'],
                     'rating': snapshot.get('rating')})
    return {
        'handle': handle,
        'since': days[0]['date'],
        'newly_solved': days[-1]['total'] - days[0]['total'],
        'days': days,
    }
 
 
# ---------------------------------------------------------------
# Daily update (started by a timer, not by the web link)
# ---------------------------------------------------------------
def run_daily_update():
    """Saves today's numbers for every student on the list."""
    updated = []
    failed = []
    for handle in get_students():
        saved = load_snapshots(handle, 1)
        if saved and is_fresh(saved[0], DAILY_AGE):
            updated.append(handle)               # already done, e.g. if this run is a retry
        elif make_snapshot(handle)[0]:
            updated.append(handle)
        else:
            failed.append(handle)                # wrong handle, or Codeforces didn't answer
    result = {'updated': updated, 'failed': failed}
    print('Daily update:', result)               # shows up in the function's logs
    return result
 
 
# ---------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------
def respond(status_code, body):
    """Wraps an answer in the format AWS expects."""
    return {
        'statusCode': status_code,
        'headers': {'Content-Type': 'application/json'},
        'body': json.dumps(body),
    }
 
 
def split_list(text):
    """'a, b,c' -> ['a', 'b', 'c']"""
    return [item.strip() for item in (text or '').split(',') if item.strip()]
 
 
def has_secret(name, given):
    """True if `given` matches the secret saved in AWS under `name` (TRAINER_KEY or JOIN_CODE)."""
    secret = os.environ.get(name, '')
    if not secret:
        return False                             # not set in AWS -> nobody gets in
    return hmac.compare_digest(str(given or '').encode(), secret.encode())   # a safe way to do ==
 
 
def get_params(event):
    """The request details, from the link (GET), the message body (POST) or the Lambda test button."""
    if 'requestContext' not in event:
        return event.get('queryStringParameters') or event
    params = dict(event.get('queryStringParameters') or {})
    body = event.get('body') or ''
    try:
        if event.get('isBase64Encoded'):
            body = base64.b64decode(body).decode()
        sent = json.loads(body) if body else {}
        if isinstance(sent, dict):
            params.update({key: str(value) for key, value in sent.items()})
    except ValueError:
        pass                                     # not a message we understand -> ignore it
    return params
 
 
def handle_join(params):
    """A student adds themselves with the club's join code."""
    handle = (params.get('handle') or '').strip()
    if not handle:
        return respond(400, {'error': 'Please give a handle'})
    if not has_secret('JOIN_CODE', (params.get('code') or '').strip()):
        return respond(403, {'error': 'That club code is wrong. Ask your trainer for it.'})
    if len(get_students()) >= MAX_STUDENTS:
        return respond(400, {'error': 'The student list is full. Tell your trainer.'})
    report = build_student_report(handle, MAX_AGE)   # also checks that the user exists
    if report is None:
        return respond(404, {'error': f'User {handle} not found (or Codeforces could not be reached)'})
    add_student(report['handle'])
    return respond(200, {'joined': report['handle']})
 
 
def handle_add(params):
    """The trainer adds one or more students."""
    wanted = list(dict.fromkeys(split_list(params.get('handles'))))   # without repeats
    if not wanted:
        return respond(400, {'error': 'Please give at least one username'})
    if len(get_students()) + len(wanted) > MAX_STUDENTS:
        return respond(400, {'error': f'The list can hold {MAX_STUDENTS} students.'})
    found, not_found = find_users(wanted)
    if found is None:
        return respond(502, {'error': 'Codeforces could not be reached. Try again in a minute.'})
    for name in found:
        add_student(name)
    return respond(200, {'added': found, 'not_found': not_found, 'students': get_students()})
 
 
def handle_assign(params):
    """The trainer assigns a new homework."""
    ids = read_problem_ids(params.get('problems'))
    if not ids:
        return respond(400, {'error': 'Please give at least one problem, like 4A'})
    if len(ids) > MAX_PROBLEMS:
        return respond(400, {'error': f'One homework can have up to {MAX_PROBLEMS} problems.'})
    due = (params.get('due') or '').strip()
    if due and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', due):
        return respond(400, {'error': 'Please give the due date like 2027-01-15'})
    if len(get_homework()) >= MAX_HOMEWORK:
        return respond(400, {'error': 'Too many homeworks are saved. Remove an old one first.'})
    problems, not_found = look_up_problems(ids)
    if problems is None:
        return respond(502, {'error': 'Codeforces could not be reached. Try again in a minute.'})
    if not_found:                                # save nothing, so the trainer can fix the typo
        return respond(400, {'error': 'Not found on Codeforces: ' + ', '.join(not_found) + '. Nothing was assigned.'})
    now = datetime.now(JORDAN_TIME)
    title = (params.get('title') or '').strip()[:80] or 'Homework ' + now.strftime('%d/%m/%Y')
    table.put_item(Item={'handle': HOMEWORK_LIST, 'date': now.strftime('%Y-%m-%d %H:%M:%S.%f'),
                         'title': title, 'due': due, 'problems': json.dumps(problems)})
    return respond(200, {'homework': get_homework()})
 
 
def lambda_handler(event, context):
    """AWS calls this function. The request details are in `event`."""
    # Web requests always have a 'requestContext', so the link can't start the daily update.
    if event.get('action') == 'daily_update' and 'requestContext' not in event:
        return run_daily_update()
 
    params = get_params(event)
    action = params.get('action', 'student')
 
    if action in TRAINER_ACTIONS and not has_secret('TRAINER_KEY', params.get('key')):
        return respond(403, {'error': 'This is for the trainer only'})
    if action in CHANGE_ACTIONS and 'requestContext' in event:
        # Changes must be sent as POST, so opening or previewing a link can't change anything
        if event['requestContext'].get('http', {}).get('method') != 'POST':
            return respond(405, {'error': 'Please use the page to make changes'})
 
    if action == 'join':
        return handle_join(params)
    if action == 'trainer_home':
        return respond(200, {'students': get_students(), 'homework': get_homework()})
    if action == 'assign_homework':
        return handle_assign(params)
    if action == 'remove_homework':
        table.delete_item(Key={'handle': HOMEWORK_LIST, 'date': params.get('id') or 'none'})
        return respond(200, {'homework': get_homework()})
    if action == 'add_students':
        return handle_add(params)
    if action == 'remove_student':
        remove_student((params.get('handle') or '').strip())
        return respond(200, {'students': get_students()})
 
    if action == 'student':
        handle = (params.get('handle') or '').strip()
        if not handle:
            return respond(400, {'error': 'Please give a handle, e.g. ?handle=tourist'})
        max_age = REFRESH_AGE if params.get('refresh') else MAX_AGE
        report = build_student_report(handle, max_age)
        if report is None:
            return respond(404, {'error': f'User {handle} not found (or Codeforces could not be reached)'})
        joined = is_student(report['handle'])
        homework = get_student_homework(report['handle']) if joined else []   # for club members
        return respond(200, {**report, 'joined': joined, 'homework': homework})
 
    if action == 'progress':
        handle = (params.get('handle') or '').strip()
        if not handle:
            return respond(400, {'error': 'Please give a handle, e.g. ?action=progress&handle=tourist'})
        progress = build_progress(handle)
        if progress is None:
            return respond(404, {'error': f'Nothing saved for {handle} yet. Open their report first.'})
        return respond(200, progress)
 
    # No handles in the request -> use the whole student list
    handles = split_list(params.get('handles')) or get_students()
 
    if action == 'leaderboard':
        return respond(200, build_leaderboard(handles))
    if action == 'group_topics':
        return respond(200, build_group_topics(handles))
    if action == 'homework':
        problems = split_list((params.get('problems') or '').replace(' ', ','))
        if not problems:
            return respond(400, {'error': 'Please give problems, e.g. ?problems=4A,1A'})
        return respond(200, build_homework(handles, problems))
 
    return respond(400, {'error': f'Unknown action: {action}'})
 