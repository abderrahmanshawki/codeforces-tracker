import time
import requests

# ---------------------------------------------------------------
# Settings
# ---------------------------------------------------------------
API_URL = 'https://codeforces.com/api/'
WEEK = 7 * 24 * 60 * 60          # seconds in a week
MONTH = 30 * 24 * 60 * 60        # seconds in 30 days
UNRATED = 9999                   # stand-in rating for problems with no difficulty
MIN_SOLVED = 10                  # solves needed in a topic before moving to a new one
WAIT_SECONDS = 2                 # pause between Codeforces requests (rate limit)
HOW_MANY = 3                     # how many problems to recommend
NEW_TOPIC_DROP = 300             # how much easier to start a brand-new topic
COMFORT_SOLVED = 5               # solves in a topic before going above the user's rating
STRETCH = 200                    # how far above their rating once comfortable
CORE_TOPICS = ['implementation', 'math', 'greedy', 'brute force',
               'constructive algorithms', 'sortings', 'strings',
               'number theory', 'binary search', 'two pointers',
               'dp', 'graphs', 'dfs and similar', 'trees',
               'data structures']


# ---------------------------------------------------------------
# Talking to Codeforces
# ---------------------------------------------------------------
def fetch(method, params):
    """Ask Codeforces for data. Returns the 'result' part, or None if anything failed."""
    time.sleep(WAIT_SECONDS)
    try:
        data = requests.get(API_URL + method, params=params, timeout=15).json()
    except (requests.RequestException, ValueError):
        return None                      # no internet, timeout, or a broken reply
    if data.get('status') != 'OK':
        return None                      # e.g. user not found, or rate limit hit
    return data['result']


def make_problem_id(problem):
    """Turn a problem (or a problem statistic) into an ID like '1900A'."""
    return str(problem.get('contestId')) + problem.get('index', '')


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

    for sub in reversed(submissions):            # oldest first → first solve time is kept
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
    result = fetch('problemset.problems', {'tags': topic})
    if result is None:
        return None

    solved_counts = {}
    for stat in result['problemStatistics']:
        solved_counts[make_problem_id(stat)] = stat['solvedCount']

    candidates = []
    for cand in result['problems']:
        cand_rating = cand.get('rating')
        if cand_rating is None:
            continue                             # no difficulty → skip
        if not (min_dif <= cand_rating <= max_dif):
            continue                             # outside the range → skip
        cand_id = make_problem_id(cand)
        if cand_id in solved:
            continue                             # already solved → skip
        candidates.append((cand, solved_counts.get(cand_id, 0)))

    candidates = sorted(candidates, key=lambda c: c[1], reverse=True)
    return candidates[:HOW_MANY]


# ---------------------------------------------------------------
# Printing
# ---------------------------------------------------------------
def print_report(user, solved, topics, difficulties, last_week, last_month):
    print()
    print(f"User: {user['handle']}")
    print(f"Rank: {user.get('rank', 'unrated')}")
    print(f"Rating: {user.get('rating', 'unrated')}")
    print(f"Max rating: {user.get('maxRating', 'unrated')}")
    print(f'Problems solved: {len(solved)}')

    print()
    print('Recent Activity:')
    print(f'Solved Last Month: {last_month}')
    print(f'Solved Last Week: {last_week}')

    sorted_topics = sorted(topics.items(), key=lambda t: t[1], reverse=True)
    strongest = sorted_topics[:5]
    weakest = sorted_topics[5:][-5:]
    print()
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
    for difficulty, count in sorted(difficulties.items()):
        if difficulty != UNRATED:
            print(f'{difficulty}: {count}')
        else:
            print(f'Unrated: {count}')


def print_recommendations(topic, min_dif, max_dif, recommendations):
    print()
    if min_dif == max_dif:
        difficulty_text = f'{min_dif}'
    else:
        difficulty_text = f'{min_dif}-{max_dif}'
    print(f'Recommended problems ({topic}, {difficulty_text}):')
    if recommendations is None:
        print('Could not reach Codeforces to get recommendations.')
        return
    if not recommendations:
        print('No problems found for this topic right now.')
        return
    for cand, count in recommendations:
        cand_link = f"https://codeforces.com/problemset/problem/{cand.get('contestId')}/{cand['index']}"
        print(f"{cand['name']} ({make_problem_id(cand)}) - solved by {count}")
        print(f'  {cand_link}')


# ---------------------------------------------------------------
# Trainer tools
# ---------------------------------------------------------------
def read_list(filename):
    """Reads a text file and returns its non-empty lines as a list, or None if the file is missing."""
    try:
        with open(filename) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return None

    items = []
    for line in lines:
        line = line.strip()
        if line:
            items.append(line)

    return items


def check_homework(handles, problems):
    """For each student, which homework problems they solved (True/False), or None if not found."""
    results = {}
    for number, handle in enumerate(handles, start=1):
        print(f'Checking {handle} ({number}/{len(handles)})...')
        stats = analyze_submissions(handle)
        if stats is None:
            results[handle] = None               # user not found (or Codeforces unreachable)
            continue
        solved_set = stats[0]
        solutions = []
        for problem in problems:
            solutions.append(problem.upper() in solved_set)
        results[handle] = solutions
    return results


def print_homework_table(results, problems):
    """Prints a table of which student solved which homework problem."""
    # How wide each column should be, so everything lines up
    name_width = max([len('Student')] + [len(handle) for handle in results]) + 2
    col_width = max([len(p) for p in problems] + [3]) + 2

    # Header row: Student | each problem | Total
    header = 'Student'.ljust(name_width)
    for problem in problems:
        header += problem.upper().center(col_width)
    header += ' Total'

    print()
    print(f'Homework check ({len(problems)} problems)')
    print(header)
    print('-' * len(header))

    # One row per student
    for handle, solutions in results.items():
        row = handle.ljust(name_width)
        if solutions is None:
            print(row + '(user not found)')
            continue
        for done in solutions:
            if done:
                row += '✓'.center(col_width)
            else:
                row += '✗'.center(col_width)
        row += f' {sum(solutions)}/{len(problems)}'
        print(row)
def get_group_stats(handles):
    """Runs analyze_submissions for every student. Returns handle -> stats (or None if not found)."""
    group_stats = {}
    for number, handle in enumerate(handles, start=1):
        print(f'Checking {handle} ({number}/{len(handles)})...')
        group_stats[handle] = analyze_submissions(handle)
    return group_stats

def build_leaderboard(group_stats):
    """Turns everyone's stats into ranked rows (handle, week, month, total), plus a list of handles not found."""
    rows = []
    not_found = []
    for handle, stats in group_stats.items():
        if stats is None:
            not_found.append(handle)
            continue
        solved, topics, difficulties, last_week, last_month = stats
        rows.append((handle, last_week, last_month, len(solved)))

    # most solved this week first; ties broken by this month, then by total
    rows = sorted(rows, key=lambda row: (row[1], row[2], row[3]), reverse=True)
    return rows, not_found

def print_leaderboard(rows, not_found):
    """Prints the ranked leaderboard table."""
    print()
    print(f'Group leaderboard ({len(rows)} students)')
    if not rows:
        print('No students to show.')
    else:
        name_width = max([len('Student')] + [len(row[0]) for row in rows]) + 2
        header = ('#'.ljust(5) + 'Student'.ljust(name_width)
                  + 'This week'.rjust(11) + 'This month'.rjust(12) + 'Total'.rjust(8))
        print(header)
        print('-' * len(header))
        for rank, (handle, week, month, total) in enumerate(rows, start=1):
            row = (str(rank).ljust(5) + handle.ljust(name_width)
                   + str(week).rjust(11) + str(month).rjust(12) + str(total).rjust(8))
            if week == 0:
                row += '   inactive this week'
            print(row)

    if not_found:
        print()
        print('Not found: ' + ', '.join(not_found))

def leaderboard():
    students = read_list('students.txt')
    if students is None:
        print('Could not find students.txt')
        return
    group_stats = get_group_stats(students)
    rows, not_found = build_leaderboard(group_stats)
    print_leaderboard(rows, not_found)

# ---------------------------------------------------------------
# Main part
# ---------------------------------------------------------------
def student_report():
    handle = input('Please enter your handle: ').strip()

    user = get_user_info(handle)
    if user is None:
        print('User Not Found! (or Codeforces could not be reached)')
        return

    stats = analyze_submissions(user['handle'])
    if stats is None:
        print('Could not get the submissions from Codeforces. Try again in a minute.')
        return
    solved, topics, difficulties, last_week, last_month = stats

    print_report(user, solved, topics, difficulties, last_week, last_month)

    target_topic = pick_target_topic(topics)
    solved_in_topic = topics.get(target_topic, 0)
    min_dif, max_dif = get_difficulty_range(user.get('rating', 800), solved_in_topic)
    recommendations = recommend_problems(target_topic, min_dif, max_dif, solved)
    print_recommendations(target_topic, min_dif, max_dif, recommendations)


def homework_checker():
    students = read_list('students.txt')
    homework = read_list('homework.txt')
    if students is None or homework is None:
        print('Could not find students.txt or homework.txt')
        return
    results = check_homework(students, homework)
    print_homework_table(results, homework)


def main():
    print('Choose an option: ')
    print('1. Student Report')
    print('2. Homework Checker')
    print('3. Leaderboard')
    choice = input('Your choice: ').strip()
    if choice == '1':
        student_report()
    elif choice == '2':
        homework_checker()
    elif choice == '3':
        leaderboard()
    else:
        print('Invalid option!')


main()