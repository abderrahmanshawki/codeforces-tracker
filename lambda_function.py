import hmac
import json
import os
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
TRAINER_ACTIONS = ['homework', 'group_topics']   # only the trainer can use these
 
TABLE_NAME = 'codeforces-snapshots'
JORDAN_TIME = timezone(timedelta(hours=3))
MAX_AGE = 25 * 60 * 60           # reuse saved results for up to 25 hours (a day + a little extra)
REFRESH_AGE = 5 * 60             # the Refresh button fetches again only after 5 minutes
DAILY_AGE = 60 * 60              # the daily update skips students updated in the last hour
HISTORY_DAYS = 90                # how many saved days the progress report shows
 
table = boto3.resource('dynamodb', region_name='eu-north-1').Table(TABLE_NAME)
topic_cache = {}                 # problem lists already downloaded, so we don't ask again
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
 
 
def fetch(method, params):
    """Ask Codeforces for data. Returns the 'result' part, or None if anything failed."""
    for attempt in range(MAX_TRIES):
        data = fetch_once(method, params)
        if data.get('status') == 'OK':
            return data['result']
        if 'limit exceeded' not in data.get('comment', '').lower():
            return None                          # a real error, so trying again won't help
    return None
 
 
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
 
 
def get_group_stats(handles):
    """Runs analyze_submissions for every student. Returns handle -> stats (or None if not found)."""
    group_stats = {}
    for handle in handles:
        group_stats[handle] = analyze_submissions(handle)
    return group_stats
 
 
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
    }
    if rating is not None:
        snapshot['rating'] = rating
    if report is not None:
        snapshot['report'] = json.dumps(report)  # the whole report, ready to send again
    try:
        table.put_item(Item=snapshot)
        saved = True
    except (ClientError, BotoCoreError) as error:
        print('Could not save snapshot:', error)  # shows up in the function's logs
        saved = False
    return snapshot, saved
 
 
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
 
 
def get_group_snapshots(handles):
    """Like get_group_stats, but uses saved results when they are fresh enough."""
    group = {}
    for handle in handles:
        saved = load_snapshots(handle, 1)
        if saved and is_fresh(saved[0], MAX_AGE):
            group[handle] = saved[0]             # fast: no Codeforces request
            continue
        stats = analyze_submissions(handle)
        if stats is None:
            group[handle] = None
        else:
            group[handle] = save_snapshot(handle, stats)[0]
    return group
 
 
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
    return fetch_student_report(handle) or saved_report   # an old report is better than none
 
 
def fetch_student_report(handle):
    """Makes a new report from Codeforces and saves it. Returns None if the user wasn't found."""
    user = get_user_info(handle)
    if user is None:
        return None
    stats = analyze_submissions(user['handle'])
    if stats is None:
        return None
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
    save_snapshot(user['handle'], stats, user.get('rating'), report if recommendations is not None else None)
    return report
 
 
def build_homework(handles, problems):
    """Which student solved which homework problem."""
    problems = [p.upper() for p in problems]
    students = []
    not_found = []
    for handle, stats in get_group_stats(handles).items():
        if stats is None:
            not_found.append(handle)
            continue
        solved = stats[0]
        done = {problem: problem in solved for problem in problems}
        students.append({'handle': handle, 'solved': done, 'total': sum(done.values())})
    return {'problems': problems, 'students': students, 'not_found': not_found}
 
 
def build_leaderboard(handles):
    """Students ranked by problems solved this week, then this month, then in total."""
    rows = []
    not_found = []
    for handle, snapshot in get_group_snapshots(handles).items():
        if snapshot is None:
            not_found.append(handle)
            continue
        updated = datetime.fromtimestamp(snapshot['saved_at'], JORDAN_TIME)
        rows.append({'handle': handle, 'this_week': snapshot['this_week'],
                     'this_month': snapshot['this_month'], 'total': snapshot['total'],
                     'inactive_this_week': snapshot['this_week'] == 0,
                     'updated': updated.strftime('%Y-%m-%d %H:%M')})
    rows = sorted(rows, key=lambda r: (r['this_week'], r['this_month'], r['total']), reverse=True)
    for rank, row in enumerate(rows, start=1):
        row['rank'] = rank
    return {'leaderboard': rows, 'not_found': not_found}
 
 
def build_group_topics(handles, how_many=5):
    """The core topics where the most students are weak."""
    group = get_group_snapshots(handles)
    found = [snapshot for snapshot in group.values() if snapshot is not None]
    not_found = [handle for handle, snapshot in group.items() if snapshot is None]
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
    return {'students_found': len(found), 'weak_topics': rows[:how_many], 'not_found': not_found}
 
 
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
    """Saves today's numbers for every student in the STUDENTS list."""
    updated = []
    failed = []
    for handle in split_list(os.environ.get('STUDENTS')):
        saved = load_snapshots(handle, 1)
        if saved and is_fresh(saved[0], DAILY_AGE):
            updated.append(handle)               # already done, e.g. if this run is a retry
        elif fetch_student_report(handle):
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
 
 
def is_trainer(params):
    """True if the request has the right secret key (saved in AWS as TRAINER_KEY)."""
    secret = os.environ.get('TRAINER_KEY', '')
    given = params.get('key') or ''
    if not secret:
        return False                             # no key set in AWS -> nobody gets in
    return hmac.compare_digest(given.encode(), secret.encode())   # a safe way to do given == secret
 
 
def lambda_handler(event, context):
    """AWS calls this function. The request details are in `event`."""
    # Web requests always have a 'requestContext', so the link can't start the daily update.
    if event.get('action') == 'daily_update' and 'requestContext' not in event:
        return run_daily_update()
 
    # From a web link the details arrive in 'queryStringParameters';
    # from the Lambda test button they are the event itself.
    params = event.get('queryStringParameters') or event
    action = params.get('action', 'student')
 
    if action in TRAINER_ACTIONS and not is_trainer(params):
        return respond(403, {'error': 'This is for the trainer only'})
 
    if action == 'student':
        handle = (params.get('handle') or '').strip()
        if not handle:
            return respond(400, {'error': 'Please give a handle, e.g. ?handle=tourist'})
        max_age = REFRESH_AGE if params.get('refresh') else MAX_AGE
        report = build_student_report(handle, max_age)
        if report is None:
            return respond(404, {'error': f'User {handle} not found (or Codeforces could not be reached)'})
        return respond(200, report)
 
    if action == 'progress':
        handle = (params.get('handle') or '').strip()
        if not handle:
            return respond(400, {'error': 'Please give a handle, e.g. ?action=progress&handle=tourist'})
        progress = build_progress(handle)
        if progress is None:
            return respond(404, {'error': f'Nothing saved for {handle} yet. Open their report first.'})
        return respond(200, progress)
 
    # No handles in the request -> use the whole STUDENTS list
    handles = split_list(params.get('handles') or os.environ.get('STUDENTS'))
    if not handles:
        return respond(400, {'error': 'Please give student handles, e.g. ?handles=tourist,Petr'})
 
    if action == 'leaderboard':
        return respond(200, build_leaderboard(handles))
    if action == 'group_topics':
        return respond(200, build_group_topics(handles))
    if action == 'homework':
        problems = split_list(params.get('problems'))
        if not problems:
            return respond(400, {'error': 'Please give problems, e.g. ?problems=4A,1A'})
        return respond(200, build_homework(handles, problems))
 
    return respond(400, {'error': f'Unknown action: {action}'})
 