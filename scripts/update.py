#!/usr/bin/env python3
"""Fetch official JBV information locally; publish only validated, attributable facts."""
import argparse
import calendar
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

from scripts.history import collect_history
from scripts.parsers import discover_volleyball_world_japan_match_urls, normalize, parse_article, parse_profile_image, parse_profiles, parse_roster, parse_individual_roster, parse_mixed_seedlist, parse_mixed_status_roster, parse_registration_roster, parse_calendar, parse_jva_calendar, parse_jva_final_standings, parse_jva_teams, parse_volleyball_world_final_standings, parse_volleyball_world_match, parse_volleyball_world_teams, safe_url, soup_body, stable_id

ROOT = Path(__file__).resolve().parents[1]
UA = 'BeachNote/1.0 (+https://github.com/misoclub-apps/mc-beach-volleyball; local periodic index)'


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


class Fetcher:
    def __init__(self, interval, offline=False, allowed_hosts=None, max_retries=5):
        self.cache = ROOT / '.cache/http'
        self.cache.mkdir(parents=True, exist_ok=True)
        self.interval, self.offline, self.last = interval, offline, 0
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers['User-Agent'] = UA
        self.session.headers['Accept-Encoding'] = 'gzip, deflate'
        self.allowed_hosts = set(allowed_hosts or ['www.jbv.jp', 'jbv.jp'])
        self.records, self.robots, self.warnings = {}, {}, []

    def cached(self, url):
        key = hashlib.sha256(url.encode()).hexdigest()
        path = self.cache / key
        return path.read_bytes() if path.exists() else None

    def get(self, url, robots=False, form=None):
        parts = urlparse(url)
        if parts.scheme != 'https' or parts.hostname not in self.allowed_hosts:
            raise ValueError(f'取得対象外のURL: {url}')
        if not robots and parts.hostname in self.robots and not self.robots[parts.hostname].can_fetch(UA, url):
            raise ValueError(f'robots.txtで取得禁止: {url}')
        cache_identity = url if form is None else url + '\nPOST ' + json.dumps(form, sort_keys=True, ensure_ascii=False)
        key = hashlib.sha256(cache_identity.encode()).hexdigest()
        path, meta_path = self.cache / key, self.cache / (key + '.json')
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        if self.offline:
            if not path.exists():
                raise ValueError(f'キャッシュなし: {url}')
            self.records[url] = meta
            return path.read_bytes()
        headers = {}
        if path.exists() and form is None:
            for field, header in [('etag', 'If-None-Match'), ('lastModified', 'If-Modified-Since')]:
                if meta.get(field):
                    headers[header] = meta[field]
        for attempt in range(self.max_retries + 1):
            time.sleep(max(0, self.interval - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            response = None
            try:
                # Never follow a redirect to an unconfigured external/private host.
                request = self.session.get if form is None else self.session.post
                options = {'headers': headers, 'timeout': (10, 40),
                           'allow_redirects': False, 'stream': True}
                if form is not None:
                    options['data'] = form
                response = request(url, **options)
                if response.status_code == 304 and path.exists():
                    data = path.read_bytes()
                else:
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise requests.HTTPError(f'未対応HTTP応答 {response.status_code}: {url}', response=response)
                    chunks, size = [], 0
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > 30 * 1024 * 1024:
                            raise ValueError('ファイルが30MBを超えています')
                        chunks.append(chunk)
                    data = b''.join(chunks)
                    if urlparse(url).path.lower().endswith('.pdf') and not data.startswith(b'%PDF'):
                        raise requests.ConnectionError('PDFではない一時応答です')
                    path.write_bytes(data)
                meta = {'url': url, 'checkedAt': now(), 'sha256': hashlib.sha256(data).hexdigest(),
                        'etag': response.headers.get('ETag', meta.get('etag')),
                        'lastModified': response.headers.get('Last-Modified', meta.get('lastModified'))}
                write_json(meta_path, meta)
                self.records[url] = meta
                return data
            except requests.RequestException as error:
                status = getattr(getattr(error, 'response', None), 'status_code', None)
                retryable = status in (408, 429) or (status is not None and status >= 500) or status is None
                if not retryable or attempt >= self.max_retries:
                    raise
                retry_after = response.headers.get('Retry-After') if response is not None else None
                delay = min(int(retry_after), 60) if retry_after and retry_after.isdigit() else min(2 ** (attempt + 1), 16)
                print(f'[retry {attempt + 1}/{self.max_retries}] {status or type(error).__name__}: {url} ({delay}秒後)', flush=True)
                time.sleep(delay)
            finally:
                if response is not None:
                    response.close()

    def check_robots(self):
        if self.offline:
            return
        for host in sorted(self.allowed_hosts - {'jbv.jp'}):
            url = f'https://{host}/robots.txt'
            try:
                data = self.get(url, robots=True)
                rp = RobotFileParser(url)
                rp.parse(data.decode('utf-8', errors='replace').splitlines())
                self.robots[host] = rp
                self.interval = max(self.interval, rp.crawl_delay(UA) or rp.crawl_delay('*') or 0)
            except requests.HTTPError as error:
                if error.response.status_code in (404, 410):
                    continue
                # A server-side robots error is recorded, not interpreted as permission.
                self.warnings.append(f'robots.txt取得不可 (HTTP {error.response.status_code})。低頻度・公開ページのみ取得。運用条件は別途確認してください。')


def discover(fetcher, config, issues):
    pages, profiles, calendar = {}, [], []
    for url in config['seeds']:
        try:
            html = fetcher.get(url)
            soup, body = soup_body(html)
            if '/players/' in url:
                profiles += parse_profiles(html, url)
            if '/convention/' in url or '/convention-jva/' in url:
                calendar += parse_calendar(html, url, config['year'])
            if '/beach_international/' in url:
                calendar += parse_jva_calendar(html, url, config['year'])
            for a in soup.select('a[href]'):
                link = safe_url(url, a['href'])
                if link and re.match(r'https://www\.jbv\.jp/(news|schedule)/entry-\d+\.html$', link):
                    pages[link] = a.get_text(' ', strip=True)
        except Exception as error:
            issues.append({'url': url, 'kind': 'discovery', 'message': str(error)})
    for index, profile in enumerate(profiles, 1):
        print(f'[profile {index}/{len(profiles)}] {profile["name"]}', flush=True)
        try:
            portrait = parse_profile_image(fetcher.get(profile['profileUrl']), profile['profileUrl'], profile['name'])
            if portrait:
                profile['imageUrl'] = portrait
            else:
                issues.append({'url': profile['profileUrl'], 'kind': 'profile-image',
                               'message': '個別プロフィールの本人画像を確認できないため一覧画像を使用'})
        except Exception as error:
            cached = fetcher.cached(profile['profileUrl'])
            portrait = parse_profile_image(cached, profile['profileUrl'], profile['name']) if cached else None
            if portrait:
                profile['imageUrl'] = portrait
                issues.append({'url': profile['profileUrl'], 'kind': 'profile-image',
                               'message': f'個別ページの再取得失敗。保存済みページの画像を維持: {error}'})
            else:
                issues.append({'url': profile['profileUrl'], 'kind': 'profile-image', 'message': str(error)})
    for url in config.get('extraPages', []):
        pages[url] = '追加対象'
    return pages, profiles, calendar


def compile_players(events, profiles, aliases):
    display_aliases = {normalize(k): v.strip() for k, v in aliases.items()}
    aliases = {key: normalize(value) for key, value in display_aliases.items()}
    def key(name, gender):
        norm = normalize(name)
        return gender + ':' + aliases.get(norm, norm)
    players = {}
    def player(name, gender, profile=None):
        canonical = key(name, gender)
        pid = stable_id('p-', canonical)
        display_name = display_aliases.get(normalize(name), name)
        if pid not in players:
            players[pid] = {'id': pid, 'name': display_name, 'gender': gender, 'aliases': [], 'roman': '',
                            'profileUrl': None, 'imageUrl': None}
        p = players[pid]
        if name not in p['aliases']:
            p['aliases'].append(name)
        if profile:
            p.update({k: profile[k] for k in ('name', 'roman', 'profileUrl', 'imageUrl')})
        return pid
    for p in profiles:
        player(p['name'], p['gender'], p)
    for event in events:
        for entry in event['entries']:
            entry['playerIds'] = [player(name, entry['gender']) for name in entry.pop('names')]
    return sorted(players.values(), key=lambda p: p['name'])


def validate(dataset):
    players = {p['id'] for p in dataset['players']}
    if len(players) != len(dataset['players']):
        raise ValueError('選手IDが重複しています')
    for e in dataset['events']:
        if e['startDate'] and e['endDate'] < e['startDate']:
            raise ValueError(f'日付の前後が不正: {e["id"]}')
        members = set()
        for entry in e['entries']:
            if len(entry['playerIds']) not in (1, 2) or len(set(entry['playerIds'])) != len(entry['playerIds']):
                raise ValueError(f'ペア情報が不正: {e["id"]}')
            for pid in entry['playerIds']:
                if pid not in players or pid in members:
                    raise ValueError(f'名簿の重複または不明な選手: {e["id"]} / {pid}')
                members.add(pid)
            if entry['status'] not in ('entered', 'reserve', 'withdrawn', 'completed', 'resultPending', 'resultUnavailable'):
                raise ValueError('不明な参加状態')
            if entry['status'] == 'completed' and (not isinstance(entry.get('rank'), int) or entry['rank'] < 1 or not entry.get('resultLabel')):
                raise ValueError('最終順位が不正です')
            if not entry.get('sourceUrl'):
                raise ValueError(f'出典のない参加情報: {e["id"]} / {entry.get("status")} / {entry.get("playerIds")}')
        for match in e.get('matches', []):
            if match['home']['countryCode'] != 'JPN' and match['away']['countryCode'] != 'JPN':
                raise ValueError('日本が関係しない国際試合です')
            if not match.get('sourceUrl') or not match.get('id'):
                raise ValueError('出典のない国際試合です')


def merge_history_entries(result_event, pending_event):
    """Keep official roster links when a final table omits or replaces a player."""
    completed_genders = {entry['gender'] for entry in result_event['entries']}
    ranked = {(entry['gender'], tuple(normalize(name) for name in entry['names']))
              for entry in result_event['entries'] if entry['status'] == 'completed'}
    result_event['entries'].extend(
        entry for entry in pending_event['entries']
        if entry['gender'] not in completed_genders
        or (entry['gender'], tuple(normalize(name) for name in entry['names'])) not in ranked
    )
    if any(entry['status'] == 'resultPending' for entry in result_event['entries']):
        result_event['entryStatus'] = 'resultPending'


def apply_event_overrides(event, overrides):
    """Preserve public event IDs when an official calendar adds a detail URL."""
    preserved_id = overrides.get('eventIds', {}).get(event['sourceUrl'])
    if preserved_id:
        event['id'] = preserved_id
    event.update(overrides.get('events', {}).get(event['id'], {}))


def merge_volleyball_world_entries(event, official_entries, aliases):
    """Replace international entries while preserving known Japanese display names."""
    canonical = {normalize(k): normalize(v) for k, v in aliases.items()}

    def team_key(entry):
        return (entry['gender'], tuple(sorted(canonical.get(normalize(n), normalize(n)) for n in entry['names'])))

    existing = {team_key(entry): entry for entry in event['entries']}
    merged = []
    for official in official_entries:
        current = existing.get(team_key(official))
        if current:
            current.update({key: value for key, value in official.items() if key != 'names'})
            merged.append(current)
        else:
            official['names'] = [canonical.get(normalize(name), name.strip()) for name in official['names']]
            merged.append(official)
    event['entries'] = merged


def match_volleyball_world_standings(standings, official_entries):
    """Match unlinked final-table names to the same event's official team list."""
    for result in standings:
        if result['externalTeamId'] is not None:
            continue
        label_parts = [normalize(part) for part in result['teamLabel'].split('/')]
        def name_matches(label, full_name):
            parts = full_name.split()
            return label in {normalize(parts[0]), normalize(parts[-1])}
        matches = [entry for entry in official_entries
                   if entry['gender'] == result['gender'] and len(label_parts) == 2 and
                   len(entry['names']) == 2 and
                   all(name_matches(label, name) for label, name in zip(label_parts, entry['names']))]
        if len(matches) != 1:
            raise ValueError(f'公式最終順位のチーム照合が不確実です: {result["teamLabel"]} / {len(matches)}件')
        result['externalTeamId'] = matches[0]['externalTeamId']
    return standings


def collect_volleyball_world(events, fetcher, config, profiles, aliases, issues, as_of, result_reviews=None):
    """Collect JPN teams and explicitly configured official match pages only."""
    sources = config.get('volleyballWorldEvents', [])
    all_aliases = dict(aliases)
    jva_rosters = {}
    for source in sources:
        try:
            teams, problems = parse_jva_teams(fetcher.get(source['eventUrl']), profiles)
            for team in teams:
                for english, japanese in zip(team.pop('englishNames', []), team['names']):
                    all_aliases.setdefault(english, japanese)
                team['sourceUrl'] = source['eventUrl']
                team['checkedAt'] = fetcher.records[source['eventUrl']]['checkedAt']
            jva_rosters[source['eventUrl']] = teams
        except Exception as error:
            issues.append({'url': source['eventUrl'], 'kind': 'external', 'message': str(error)})

    for source in sources:
        event = next((item for item in events if item['sourceUrl'] == source['eventUrl']), None)
        if event is None:
            issues.append({'url': source['url'], 'kind': 'external',
                           'message': '対応するJVA大会を確認できません'})
            continue
        closed_review = (result_reviews or {}).get(event['id'], {}).get('status') == 'closed'
        jva_teams = jva_rosters.get(source['eventUrl'], [])
        if jva_teams:
            event['entries'] = jva_teams
            event['entryStatus'] = 'published'
        official_entries = []
        team_pages_complete = True
        for gender in source.get('genders', ('men', 'women')):
            for stage in ('main-draw', 'qualification', 'reserve'):
                url = f'{source["url"].rstrip("/")}/teams/{gender}/{stage}'
                try:
                    official_entries.extend(parse_volleyball_world_teams(
                        fetcher.get(url), gender, stage, url))
                except Exception as error:
                    team_pages_complete = False
                    issues.append({'url': url, 'eventId': event['id'], 'kind': 'external',
                                   'message': str(error)})
        official_entries = list({entry['externalTeamId']: entry for entry in reversed(official_entries)}.values())
        if team_pages_complete:
            merge_volleyball_world_entries(event, official_entries, all_aliases)
        if event.get('endDate') and event['endDate'] < as_of and team_pages_complete and not closed_review:
            standings, standings_complete = [], True
            for gender in source.get('genders', ('men', 'women')):
                url = f'{source["url"].rstrip("/")}/standings/{gender}/'
                try:
                    gender_results = parse_volleyball_world_final_standings(fetcher.get(url), gender, url)
                    standings.extend(gender_results)
                except Exception as error:
                    standings_complete = False
                    issues.append({'url': url, 'eventId': event['id'], 'kind': 'result',
                                   'message': str(error)})
            if standings_complete:
                try:
                    match_volleyball_world_standings(standings, official_entries)
                except ValueError as error:
                    standings_complete = False
                    issues.append({'url': source['url'], 'eventId': event['id'], 'kind': 'result',
                                   'message': str(error)})
            if standings_complete and standings:
                by_team = {result['externalTeamId']: result for result in standings}
                for entry in event['entries']:
                    result = by_team.get(entry.get('externalTeamId'))
                    if result:
                        entry.update({'status': 'completed', 'rank': result['rank'],
                                      'resultLabel': f'{result["rank"]}位', 'sourceUrl': result['sourceUrl']})
                    elif entry['status'] != 'reserve':
                        entry['status'] = 'resultPending'
                event['entryStatus'] = ('resultPending' if any(entry['status'] == 'resultPending'
                                                             for entry in event['entries']) else 'published')
                event['resultCoverage'] = 'Volleyball World公式最終順位表で確認した日本ペアの順位です。'
            elif standings_complete:
                for entry in event['entries']:
                    entry['status'] = 'resultPending'
                event['entryStatus'] = 'resultPending'
                event['resultCoverage'] = '公式最終順位表に日本ペアの順位を確認できないため、公開済み名簿を保持しています。'
            else:
                for entry in event['entries']:
                    if entry['status'] == 'entered':
                        entry['status'] = 'resultPending'
                event['entryStatus'] = 'resultPending'
                event['resultCoverage'] = '公式最終順位の読み取りを確認中です。公開済み名簿を保持しています。'
        event['matches'] = []
        match_urls = list(source.get('matchUrls', []))
        if not closed_review:
            try:
                match_urls.extend(discover_volleyball_world_japan_match_urls(
                    fetcher.get(source['url']), source['url']))
            except Exception as error:
                issues.append({'url': source['url'], 'eventId': event['id'], 'kind': 'discovery',
                               'message': str(error)})
        for url in dict.fromkeys(match_urls):
            try:
                event['matches'].append(parse_volleyball_world_match(fetcher.get(url), url))
            except Exception as error:
                issues.append({'url': url, 'eventId': event['id'], 'kind': 'external',
                               'message': str(error)})
        event.setdefault('relatedSources', []).append(
            {'url': source['url'], 'label': 'Volleyball World 公式大会ページ'})
        checked_urls = [entry['sourceUrl'] for entry in official_entries]
        if checked_urls:
            event['checkedAt'] = max(fetcher.records[url]['checkedAt'] for url in checked_urls)


def retain_unresolved_events(events, previous_events, as_of, previous_players=()):
    """Keep published player links after an event ends until final results exist."""
    existing_ids = {event['id'] for event in events}
    existing_urls = {event['sourceUrl'] for event in events}
    previous_names = {player['id']: player['name'] for player in previous_players}
    retained = 0
    for previous in previous_events:
        if previous['id'] in existing_ids or previous['sourceUrl'] in existing_urls:
            continue
        if not previous.get('entries') or not previous.get('endDate') or previous['endDate'] >= as_of:
            continue
        event = copy.deepcopy(previous)
        for entry in event['entries']:
            if 'names' not in entry and entry.get('playerIds'):
                try:
                    entry['names'] = [previous_names[player_id] for player_id in entry['playerIds']]
                except KeyError as error:
                    raise ValueError(f'保持する過去大会の選手名を復元できません: {event["id"]} / {error.args[0]}') from error
                entry.pop('playerIds', None)
            if entry['status'] == 'entered':
                entry['status'] = 'resultPending'
        event['entryStatus'] = 'resultPending'
        event['resultCoverage'] = '公式最終結果を確認中です。公開済みの参加名簿を保持しています。'
        events.append(event)
        existing_ids.add(event['id'])
        existing_urls.add(event['sourceUrl'])
        retained += 1
    return retained


def one_month_after(day):
    value = date.fromisoformat(day)
    year, month = value.year + (value.month == 12), value.month % 12 + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1])).isoformat()


def apply_result_reviews(events, reviews, as_of):
    """Close a result search only after a sourced, explicit final review."""
    known = {event['id']: event for event in events}
    for event_id, review in reviews.items():
        event = known.get(event_id)
        if not event:
            raise ValueError(f'結果確認終了の大会が見つかりません: {event_id}')
        if review.get('status') != 'closed' or not review.get('reviewedAt') or not review.get('reason') or not review.get('sources'):
            raise ValueError(f'結果確認終了の根拠が不足しています: {event_id}')
        try:
            date.fromisoformat(review['reviewedAt'])
        except ValueError as error:
            raise ValueError(f'結果確認終了の日付が不正です: {event_id}') from error
        if not all(isinstance(url, str) and urlparse(url).scheme == 'https' for url in review['sources']):
            raise ValueError(f'結果確認終了の出典URLが不正です: {event_id}')
        if as_of < one_month_after(event['endDate']) or review['reviewedAt'] < one_month_after(event['endDate']):
            raise ValueError(f'1か月経過前に結果確認を終了できません: {event_id}')
        if not any(entry['status'] in ('entered', 'resultPending', 'resultUnavailable') for entry in event['entries']):
            raise ValueError(f'結果確認終了の対象名簿がありません: {event_id}')
        for entry in event['entries']:
            if entry['status'] in ('entered', 'resultPending'):
                entry['status'] = 'resultUnavailable'
        has_completed = any(entry['status'] == 'completed' for entry in event['entries'])
        event['entryStatus'] = 'published' if has_completed else 'resultUnavailable'
        event['resultCoverage'] = ('確認できた順位だけ掲載しています。ほかのペアの最終順位は確認できませんでした。'
                                   if has_completed else '公式の最終順位を確認できませんでした。大会情報・公開済み名簿へのリンクを残しています。')
        event['resultReview'] = review


def result_followup(events, as_of, previous_events=()):
    """Put every unresolved event on the next update's explicit audit list."""
    pending, closed, resolved = [], [], []
    current_by_id = {event['id']: event for event in events}
    for previous in previous_events:
        if not any(entry['status'] == 'resultPending' for entry in previous['entries']):
            continue
        current = current_by_id.get(previous['id'])
        if current is None:
            raise ValueError(f'順位確認中の大会が更新時に消えています: {previous["id"]}')
        if not any(entry['status'] in ('resultPending', 'resultUnavailable', 'completed') for entry in current['entries']):
            raise ValueError(f'順位確認中の大会の結果状態が失われています: {previous["id"]}')
        if (sum(entry['status'] == 'completed' for entry in current['entries']) >
                sum(entry['status'] == 'completed' for entry in previous['entries'])):
            resolved.append({'eventId': current['id'], 'name': current['name'],
                             'results': [{'rank': entry['rank'], 'sourceUrl': entry['sourceUrl']}
                                         for entry in current['entries'] if entry['status'] == 'completed']})
    for event in events:
        if any(entry['status'] == 'resultUnavailable' for entry in event['entries']):
            closed.append({'eventId': event['id'], 'name': event['name'],
                           'reviewedAt': event['resultReview']['reviewedAt']})
        elif any(entry['status'] == 'resultPending' for entry in event['entries']):
            deadline = one_month_after(event['endDate'])
            pending.append({'eventId': event['id'], 'name': event['name'],
                            'sourceUrl': event['sourceUrl'], 'endDate': event['endDate'],
                            'finalReviewDue': deadline, 'action': 'finalReview' if as_of >= deadline else 'weeklyCheck'})
    return {'pending': pending, 'closed': closed, 'resolvedSincePrevious': resolved}


def run(args):
    config = json.loads((ROOT / 'config/sources.json').read_text())
    overrides = json.loads((ROOT / 'config/overrides.json').read_text())
    issues, events = [], []
    if len({h.removeprefix('www.') for h in config['allowedHosts']}) > config['maxDomains']:
        raise ValueError('取得対象が10ドメインを超えています')
    as_of = args.as_of or datetime.now(ZoneInfo('Asia/Tokyo')).date().isoformat()
    output = ROOT / 'public/data/beach.json'
    old = json.loads(output.read_text()) if output.exists() else None
    old_by_url = {event['sourceUrl']: event for event in old['events']} if old else {}
    history_urls = {
        source['url'].split('#', 1)[0]
        for source in config.get('history', {}).get('directEvents', [])
    }
    retained_past_urls = (
        set(config.get('retainPastEvents', []))
        | {source['eventUrl'] for source in config.get('individualRosters', [])}
        | {url for url in old_by_url if url.split('#', 1)[0] not in history_urls}
    )
    fetcher = Fetcher(config['requestIntervalSeconds'], args.offline, config['allowedHosts'],
                      config.get('maxRetries', 5))
    fetcher.check_robots()
    pages, profiles, calendar = discover(fetcher, config, issues)
    if not profiles or not pages:
        raise ValueError('公式サイトの取得に失敗しました。公開データは変更しません。')
    ignored = set(overrides.get('ignoredPages', []))
    candidates = [(u, t) for u, t in pages.items() if u not in ignored]
    limit = args.limit or config['maxPages']
    pdf_count = 0
    skipped = []
    for index, (url, title) in enumerate(candidates[:limit], 1):
        print(f'[{index}/{min(len(candidates), limit)}] {title[:65]}', flush=True)
        try:
            event = parse_article(fetcher.get(url), url, config['year'])
            if not event:
                skipped.append({'url': url, 'title': title, 'reason': '対応する大会日程の記載なし'})
                continue
            event['checkedAt'] = fetcher.records[url]['checkedAt']
            apply_event_overrides(event, overrides)
            is_past = bool(event['endDate'] and event['endDate'] < as_of)
            if is_past and url not in retained_past_urls:
                skipped.append({'url': url, 'title': title, 'reason': '過去大会（今回の対象外）'})
                continue
            if not event['startDate']:
                issues.append({'url': url, 'kind': 'date', 'message': '開催日の解析を確認してください'})
            individual_sources = [source for source in config.get('individualRosters', [])
                                  if source['eventUrl'] == url]
            for gender in ('men', 'women'):
                if any(source['gender'] == gender for source in individual_sources):
                    continue
                docs = [d for d in event['documents'] if d['kind'] in ('entry', 'seed') and d['gender'] == gender]
                # Latest file date takes priority; seed wins on equal date. Never fall back
                # to an older roster after the current roster failed validation.
                def doc_order(d):
                    dates = re.findall(r'20\d{6}', d['url'])
                    return (max(dates) if dates else '', d['kind'] == 'seed')
                docs.sort(key=doc_order, reverse=True)
                if not docs:
                    continue
                doc = docs[0]
                if pdf_count >= config['maxPdfs']:
                    issues.append({'url': doc['url'], 'kind': 'limit', 'message': 'PDF取得上限。次回の上限を増やしてください'})
                    event['entryStatus'] = 'review'
                    continue
                pdf_count += 1
                try:
                    data = fetcher.get(doc['url'])
                    teams, problems = parse_roster(data, gender)
                    for message in problems:
                        issues.append({'url': doc['url'], 'eventId': event['id'], 'kind': 'roster', 'message': message})
                    if problems:
                        event['entryStatus'] = 'review'
                    for team in teams:
                        team['sourceUrl'] = doc['url'] + f'#page={team["page"]}'
                        team['checkedAt'] = fetcher.records[doc['url']]['checkedAt']
                        event['entries'].append(team)
                    doc['parsed'] = bool(teams)
                except Exception as error:
                    event['entryStatus'] = 'review'
                    issues.append({'url': doc['url'], 'eventId': event['id'], 'kind': 'fetch', 'message': str(error)})
            mixed_source = next((source for source in config.get('mixedStatusRosters', [])
                                 if source['eventUrl'] == url), None)
            if mixed_source:
                doc = next((d for d in event['documents'] if d['url'] == mixed_source['documentUrl']), None)
                if not doc:
                    raise ValueError(f'公式記事の最新名簿リンクを確認できません: {mixed_source["documentUrl"]}')
                pdf_count += 1
                teams, problems = parse_mixed_status_roster(fetcher.get(doc['url']))
                if problems or len(teams) != mixed_source['expectedPairs']:
                    raise ValueError(f'男女名簿を確認してください: {doc["url"]} '
                                     f'{len(teams)}ペア / 想定{mixed_source["expectedPairs"]}ペア / {problems}')
                for team in teams:
                    team['sourceUrl'] = doc['url'] + f'#page={team["page"]}'
                    team['checkedAt'] = fetcher.records[doc['url']]['checkedAt']
                event['entries'].extend(teams)
                doc['parsed'] = True
            for source in individual_sources:
                doc = next((d for d in event['documents'] if d['url'] == source['documentUrl']), None)
                if not doc:
                    raise ValueError(f'公式記事の最新個人戦名簿リンクを確認できません: {source["documentUrl"]}')
                if pdf_count >= config['maxPdfs']:
                    raise ValueError('個人戦名簿のPDF取得上限を超えました')
                pdf_count += 1
                entries, problems = parse_individual_roster(fetcher.get(doc['url']), source['gender'])
                entered = sum(entry['status'] == 'entered' for entry in entries)
                reserves = sum(entry['status'] == 'reserve' for entry in entries)
                if problems or entered != source['expectedEntered'] or reserves != source['expectedReserves']:
                    raise ValueError(f'個人戦名簿を確認してください: {doc["url"]} '
                                     f'{entered}人・補欠{reserves}人 / {problems}')
                for entry in entries:
                    entry['sourceUrl'] = doc['url'] + f'#page={entry["page"]}'
                    entry['checkedAt'] = fetcher.records[doc['url']]['checkedAt']
                event['entries'].extend(entries)
                doc['kind'] = 'entry'
                doc['parsed'] = True
            registration_source = next((source for source in config.get('registrationRosters', [])
                                        if source['eventUrl'] == url), None)
            if registration_source and not is_past and not event['entries']:
                for gender, sex in (('men', '男'), ('women', '女')):
                    try:
                        form = {'gname': registration_source['formEvent'], 'Player1_Sex': sex}
                        data = fetcher.get(registration_source['url'], form=form)
                        teams, problems = parse_registration_roster(
                            data, gender, registration_source['eventLabel'])
                        for message in problems:
                            issues.append({'url': registration_source['url'], 'eventId': event['id'],
                                           'kind': 'roster', 'message': f'{sex}: {message}'})
                        for team in teams:
                            team['sourceUrl'] = registration_source['url']
                            team['checkedAt'] = fetcher.records[registration_source['url']]['checkedAt']
                        event['entries'].extend(teams)
                    except Exception as error:
                        event['entryStatus'] = 'review'
                        issues.append({'url': registration_source['url'], 'eventId': event['id'],
                                       'kind': 'fetch', 'message': f'{sex}: {error}'})
                event.setdefault('relatedSources', []).append({
                    'url': registration_source['url'], 'label': 'JBV公式エントリー状況'})
            if event['id'] in overrides.get('entries', {}):
                event['entries'] = overrides['entries'][event['id']]
                event['entryStatus'] = 'manual'
            elif event['entries'] and event['entryStatus'] != 'review':
                event['entryStatus'] = 'published'
            if is_past:
                previous = old_by_url.get(url)
                current_genders = {entry['gender'] for entry in event['entries']}
                if previous:
                    event['entries'].extend(
                        copy.deepcopy(entry) for entry in previous['entries']
                        if entry['gender'] not in current_genders
                    )
                for entry in event['entries']:
                    if entry['status'] == 'entered':
                        entry['status'] = 'resultPending'
                event['entryStatus'] = 'resultPending'
                event['resultCoverage'] = '公式最終結果を確認中です。公開済みの参加名簿を保持しています。'
            events.append(event)
        except Exception as error:
            issues.append({'url': url, 'kind': 'article', 'message': str(error)})
    for source in config.get('multiDayRosters', []):
        page_url, document = source['pageUrl'], source['document']
        _, body = soup_body(fetcher.get(page_url))
        if normalize(source['matchText']) not in normalize(body.get_text(' ', strip=True)):
            raise ValueError(f'複数日大会の公式ページが変わっています: {page_url}')
        links = {safe_url(page_url, a['href']) for a in body.select('a[href]')}
        if document['url'] not in links:
            raise ValueError(f'最新のシーディングPDFリンクを確認できません: {document["url"]}')
        pdf_count += 1
        raw = fetcher.get(document['url'])
        teams, problems = parse_mixed_seedlist(raw)
        if problems or len(teams) != source['expectedPairs']:
            raise ValueError(f'複数日大会の名簿を確認してください: {document["url"]} '
                             f'{len(teams)}ペア / 想定{source["expectedPairs"]}ペア / {problems}')
        is_past = source['endDate'] < as_of
        for team in teams:
            team['status'] = 'resultPending' if is_past else 'entered'
            team['sourceUrl'] = document['url'] + f'#page={team["page"]}'
            team['checkedAt'] = fetcher.records[document['url']]['checkedAt']
        events = [event for event in events if event['sourceUrl'] != page_url]
        events.append({
            'id': stable_id('e-', source['url']), 'name': source['name'],
            'officialTitle': source['name'], 'category': source['category'],
            'startDate': source['startDate'], 'endDate': source['endDate'],
            'dateLabel': source['dateLabel'], 'venue': source['venue'],
            'cancelled': False, 'sourceUrl': source['url'],
            'documents': [{'url': document['url'], 'label': document['label'],
                           'kind': 'seed', 'gender': None, 'parsed': True}],
            'entries': teams, 'entryStatus': 'resultPending' if is_past else 'published',
            'resultCoverage': '公式最終結果を確認中です。公開済みの参加名簿を保持しています。' if is_past else '',
            'checkedAt': fetcher.records[page_url]['checkedAt'],
        })
    if len(candidates) > limit:
        issues.append({'kind': 'limit', 'message': f'{len(candidates)-limit}ページが取得上限で未処理'})
    international_urls = (
        {source['eventUrl'] for source in config.get('volleyballWorldEvents', [])}
        | {source['eventUrl'] for source in config.get('htmlResults', [])}
        | {source['eventUrl'] for source in config.get('htmlRosters', [])}
    )
    for event in calendar:
        if event['endDate'] < as_of and event['sourceUrl'] not in international_urls:
            continue
        def same_event(other):
            a, b = normalize(event['name']), normalize(other['name'])
            same_championship = ('チャンピオンシップ川崎' in a and 'チャンピオンシップ川崎' in b
                                 and 'u20' in a and 'u20' in b)
            return other['startDate'] == event['startDate'] and (a in b or b in a or ('小浜' in other['name'] and '北信越' in event['name']) or same_championship)
        if not any(same_event(e) for e in events):
            event['checkedAt'] = fetcher.records[event.get('scheduleSourceUrl', event['sourceUrl'])]['checkedAt']
            apply_event_overrides(event, overrides)
            events.append(event)
    external_review = []
    for url in config.get('reviewPages', []):
        try:
            html = fetcher.get(url)
            soup, body = soup_body(html)
            external_review.append({'url': url, 'checkedAt': fetcher.records[url]['checkedAt'],
                                    'title': soup.title.get_text(strip=True) if soup.title else '',
                                    'text': body.get_text('\n', strip=True),
                                    'links': [{'label': a.get_text(' ', strip=True), 'url': safe_url(url, a['href'])} for a in body.select('a[href]')]})
        except Exception as error:
            issues.append({'url': url, 'kind': 'external', 'message': str(error)})
    write_json(ROOT / 'reports/external-review.json', external_review)
    for source in config.get('htmlRosters', []):
        event = next((e for e in events if e['sourceUrl'] == source['eventUrl']), None)
        if event is None:
            continue
        try:
            teams, problems = parse_jva_teams(fetcher.get(source['url']), profiles)
            for problem in problems:
                issues.append({'url': source['url'], 'eventId': event['id'], 'kind': 'roster', 'message': problem})
            for team in teams:
                team['sourceUrl'] = source['url']
                team['checkedAt'] = fetcher.records[source['url']]['checkedAt']
            event['entries'] = teams
            if event['endDate'] < as_of:
                for team in teams:
                    team['status'] = 'resultPending'
            event['entryStatus'] = 'review' if problems else 'resultPending' if teams and event['endDate'] < as_of else 'published' if teams else 'unpublished'
            event['documents'].append({'url': source['url'], 'label': '日本の出場メンバー（JVA）', 'kind': 'entry', 'gender': None})
        except Exception as error:
            issues.append({'url': source['url'], 'kind': 'external', 'message': str(error)})
    for source in config.get('htmlResults', []):
        event = next((e for e in events if e['sourceUrl'] == source['eventUrl']), None)
        if event is None:
            continue
        if overrides.get('resultReviews', {}).get(event['id'], {}).get('status') == 'closed':
            continue
        try:
            results, problems = parse_jva_final_standings(fetcher.get(source['url']), source['url'])
            for problem in problems:
                issues.append({'url': source['url'], 'eventId': event['id'], 'kind': 'result', 'message': problem})
            if results:
                checked_at = fetcher.records[source['url']]['checkedAt']
                for result in results:
                    result['checkedAt'] = checked_at
                event['entries'] = results
                event['entryStatus'] = 'published'
                event['documents'].append({'url': source['url'], 'label': '公式最終順位（JVA）', 'kind': 'result', 'gender': None})
        except Exception as error:
            issues.append({'url': source['url'], 'kind': 'result', 'message': str(error)})
    for source in config.get('verifiedResultArticles', []):
        event = next((e for e in events if e['sourceUrl'] == source['eventUrl']), None)
        if event is None:
            raise ValueError(f'公式記事の結果に対応する大会がありません: {source["eventUrl"]}')
        html = fetcher.get(source['url'])
        _, body = soup_body(html)
        if not re.search(source['evidencePattern'], normalize(body.get_text(' ', strip=True))):
            raise ValueError(f'公式記事の順位表記が変わっています: {source["url"]}')
        matches = [entry for entry in event['entries'] if entry['gender'] == source['gender']
                   and [normalize(name) for name in entry['names']] == [normalize(name) for name in source['names']]]
        if len(matches) != 1:
            raise ValueError(f'公式記事の順位と名簿を照合できません: {source["url"]} / {source["names"]}')
        rank = source['rank']
        matches[0].update({'status': 'completed', 'rank': rank, 'resultLabel': f'{rank}位',
                           'sourceUrl': source['url'], 'checkedAt': fetcher.records[source['url']]['checkedAt']})
        event['entryStatus'] = 'resultPending' if any(entry['status'] == 'resultPending' for entry in event['entries']) else 'published'
        event['documents'].append({'url': source['url'], 'label': '公式記事で確認した順位', 'kind': 'result', 'gender': source['gender']})
    collect_volleyball_world(events, fetcher, config, profiles, overrides.get('aliases', {}), issues, as_of,
                             overrides.get('resultReviews', {}))
    # Closed reviews stop the search for missing ranks, but verified final tables
    # still need parsing so their published placements remain in the dataset.
    history, history_pdfs = collect_history(fetcher, config, as_of)
    for result_event in history:
        result_event['id'] = overrides.get('eventIds', {}).get(
            result_event['sourceUrl'], result_event['id'])
        existing_index = next((i for i, event in enumerate(events)
                               if event['sourceUrl'] == result_event['sourceUrl']), None)
        pending_event = events[existing_index] if existing_index is not None else None
        if pending_event:
            result_event['venue'] = result_event.get('venue') or pending_event.get('venue', '')
            merge_history_entries(result_event, pending_event)
            known_documents = {document['url'] for document in result_event['documents']}
            result_event['documents'].extend(
                document for document in pending_event['documents']
                if document['url'] not in known_documents and document['kind'] != 'result'
            )
        if existing_index is None:
            events.append(result_event)
        else:
            events[existing_index] = result_event
    retain_unresolved_events(
        events,
        old['events'] if old else [],
        as_of,
        old['players'] if old else [],
    )
    apply_result_reviews(events, overrides.get('resultReviews', {}), as_of)
    followup = result_followup(events, as_of, old['events'] if old else [])
    pdf_count += history_pdfs
    if pdf_count > config['maxPdfs']:
        raise ValueError('結果PDFを含む取得上限超過')
    players = compile_players(events, profiles, overrides.get('aliases', {}))
    dataset = {'schemaVersion': 1, 'generatedAt': now(), 'checkedAt': max(r['checkedAt'] for r in fetcher.records.values()), 'asOf': as_of, 'year': config['year'],
               'coverage': {'source': 'JBV・JVA・Volleyball World・各大会主催者',
                            'description': 'JBVの年間予定・ニュース・公認大会、JVA国際大会予定、Volleyball Worldの公式チーム表から、公開済みの大会と日本選手の参加情報を選手に紐付けています。海外大会はJPNのペアと日本が関係する公式試合だけを収録し、海外の対戦相手は試合内の名前と国コードだけを表示します。開催後も大会と選手の紐付けを保持し、公式最終結果が未発表の場合は「順位確認中」と表示します。未発表の出場・順位は推測しません。',
                            'domains': sorted({urlparse(u).hostname for u in fetcher.records}),
                            'reviewedSources': [{'url': r['url'], 'title': r['title'], 'checkedAt': r['checkedAt']} for r in external_review],
                            'pagesDiscovered': len(candidates), 'pagesChecked': min(len(candidates), limit),
                            'pdfsChecked': pdf_count, 'reviewCount': len(issues), 'offline': args.offline,
                            'skippedCount': len(skipped)},
               'players': players, 'events': sorted(events, key=lambda e: (e['startDate'] or '9999', e['name'])),
               'issues': [{'eventId': i.get('eventId'), 'url': i.get('url'), 'kind': i['kind']} for i in issues]}
    validate(dataset)
    if not events or not any(e['entries'] for e in events):
        raise ValueError('有効な大会・出場データがありません。公開データは変更しません。')
    write_json(ROOT / 'reports/update.json', {'at': now(), 'issues': issues, 'skipped': skipped,
                                             'resultFollowup': followup,
                                             'warnings': fetcher.warnings, 'sources': fetcher.records})
    # Hard fetch/discovery failures must not erase the last good snapshot.
    failures = [i for i in issues if i['kind'] in ('fetch', 'discovery', 'article', 'limit', 'external', 'date')]
    if failures:
        raise ValueError(f'{len(failures)}件の取得エラー。reports/update.json を確認してください。公開データは変更しません。')
    if old:
        old_events = {e['id'] for e in old['events']}
        new_events = {e['id'] for e in events}
        write_json(ROOT / 'reports/changes.json', {'added': sorted(new_events-old_events), 'removed': sorted(old_events-new_events),
                                                  'playersBefore': len(old['players']), 'playersAfter': len(players)})
        unexpectedly_missing = [e['id'] for e in old['events'] if e['id'] not in new_events
                                and (e['endDate'] or '9999') >= as_of
                                and e['id'] not in overrides.get('removedEvents', {})]
        if unexpectedly_missing:
            raise ValueError('未開催大会が消えています。掲載変更を確認し、必要なら overrides.removedEvents に理由を記録してください: ' + ', '.join(unexpectedly_missing))
    write_json(output, dataset)
    print(f'\n完了: {len(players)}選手 / {len(events)}大会 / {sum(len(e["entries"]) for e in events)}ペア / 要確認{len(issues)}件')
    for warning in fetcher.warnings:
        print('注意:', warning)
    print('公開データ: public/data/beach.json / 詳細: reports/update.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline', action='store_true', help='保存した原本だけで再解析（ネットワーク不要）')
    parser.add_argument('--as-of', help='対象の基準日 YYYY-MM-DD（既定: 日本時間の今日）')
    parser.add_argument('--limit', type=int, help='調査用の最大記事数（超過時は公開データを変更しない）')
    args = parser.parse_args()
    lock = ROOT / '.cache/update.lock'
    lock.parent.mkdir(exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        sys.exit('更新処理が実行中です。異常終了の場合のみ .cache/update.lock を削除してください。')
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        run(args)
    except Exception as error:
        print(f'更新失敗: {error}', file=sys.stderr)
        sys.exit(1)
    finally:
        lock.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
