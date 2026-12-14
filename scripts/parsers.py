"""Conservative, deterministic parsers. Unknown layouts go to review, never guesses."""
import hashlib
import io
import re
import unicodedata
from datetime import date
from urllib.parse import urljoin, urlparse

import pdfplumber
from bs4 import BeautifulSoup


def normalize(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).translate(str.maketrans("髙﨑", "高崎")).lower()


def stable_id(prefix, value):
    return prefix + hashlib.sha256(value.encode()).hexdigest()[:14]


def safe_url(base, href):
    url = urljoin(base, href).split('#')[0]
    return url if urlparse(url).scheme in ('https', 'http') else None


def soup_body(html):
    soup = BeautifulSoup(html, 'html.parser')
    return soup, soup.select_one('#contents_Right') or soup.select_one('main') or soup


def dates_from_label(value, year):
    """Only parse a labelled event date, never a publication/entry deadline."""
    value = unicodedata.normalize('NFKC', value)
    full = re.search(r'(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日', value)
    if full:
        y, m, d = map(int, full.groups())
    else:
        full = re.search(r'(\d{1,2})\s*[/月]\s*(\d{1,2})', value)
        if not full:
            return None, None
        y, (m, d) = year, map(int, full.groups())
    try:
        start = date(y, m, d)
        tail = value[full.end():]
        # Limit to a following date, excluding start times and update annotations.
        endmatch = re.match(r'(?:日)?\s*(?:\([^)]*\))?\s*[~～〜・、,\-]\s*(?:(20\d{2})年)?(?:(\d{1,2})[/月])?(\d{1,2})(?:日|\(|$)', tail)
        end = start
        if endmatch:
            ey, em, ed = endmatch.groups()
            em = int(em) if em else m
            ey = int(ey) if ey else y + (em < m)
            end = date(ey, em, int(ed))
        if end < start:
            return None, None
        return start.isoformat(), end.isoformat()
    except ValueError:
        return None, None


def parse_profiles(html, url):
    soup, _ = soup_body(html)
    result = []
    for a in soup.select('dd a[href]'):
        href = safe_url(url, a['href'])
        if not href or not re.search(r'/players/(man|woman)/', href):
            continue
        parts = list(a.stripped_strings)
        if parts:
            card = a.find_parent('dl')
            image = card.select_one('dt img[src]') if card else None
            result.append({'name': parts[0], 'roman': parts[1] if len(parts) > 1 else '',
                           'gender': 'women' if '/woman/' in href else 'men', 'profileUrl': href,
                           'imageUrl': safe_url(url, image['src']) if image else None})
    return result


def parse_profile_image(html, url, name):
    """Return the portrait shown on the player's individual JBV profile."""
    _, body = soup_body(html)
    expected = normalize(name)
    for image in body.select('img[src]'):
        if normalize(image.get('alt', '')) == expected:
            return safe_url(url, image['src'])
    return None


def parse_article(html, url, year):
    _, body = soup_body(html)
    heading = body.find('h2')
    if not heading:
        return None
    title = heading.get_text(' ', strip=True)
    content = body.select_one('.release_entry') or body
    lines = list(content.stripped_strings)
    text = '\n'.join(lines)
    date_label = next((re.split(r'[／/:：]', x, maxsplit=1)[-1].strip() for x in lines
                       if re.match(r'^[◆●■\s]*(開催期間|開催日程|開催日時|開催日|日程|期日)[／/:：]', x)), '')
    # Some announcements put one date per following line (e.g. U20 小浜).
    label_index = next((i for i, x in enumerate(lines) if re.match(r'^[◆●■\s]*(開催期間|開催日程|開催日時|開催日|日程|期日)[／/:：]', x)), None)
    if label_index is not None:
        extra = []
        for line in lines[label_index + 1:label_index + 5]:
            if re.match(r'^[◆●■]|^(会場|募集|競技|申込)', line):
                break
            if re.search(r'20\d{2}年\d{1,2}月\d{1,2}日', line):
                extra.append(line)
        if extra:
            date_label += ' / ' + ' / '.join(extra)
    venue = next((re.split(r'[／/:：]', x, maxsplit=1)[-1].strip() for x in lines
                  if re.match(r'^[◆●■\s]*(会\s*場|開催会\s*場|開催地)[／/:：]', x)), '')
    if not date_label or not re.search(r'大会|カップ|選手権|シリーズ|キング|トーナメント|オープン|杯|CUP|OPEN', title, re.I):
        return None
    start, end = dates_from_label(date_label, year)
    explicit_dates = re.findall(r'20\d{2}年\d{1,2}月\d{1,2}日', unicodedata.normalize('NFKC', date_label))
    if len(explicit_dates) > 1:
        parsed = [dates_from_label(x, year)[0] for x in explicit_dates]
        if all(parsed):
            start, end = min(parsed), max(parsed)
    cat = re.search(r'【([^】]+)】', title)
    name = re.sub(r'＜[^＞]+＞', '', re.sub(r'^【[^】]+】\s*', '', title))
    name = re.split(r'参加チーム|エントリー|シーディング|開催中止|／開催中止|大会結果', name)[0].rstrip('／・ ')
    if name.endswith('結果'):
        name = name[:-2]
    # Keep the complete official title separately for attribution/debugging.
    documents = []
    for a in content.select('a[href]'):
        link = safe_url(url, a['href'])
        if not link or not urlparse(link).path.lower().endswith('.pdf'):
            continue
        label = a.get_text(' ', strip=True).lstrip('◆ ')
        if any(d['url'] == link for d in documents):
            continue
        gender = 'women' if re.search(r'女子|women|female', label+' '+link, re.I) else 'men' if re.search(r'男子|(?<!wo)men|male', label+' '+link, re.I) else None
        kind = ('result' if re.search(r'結果|result', label+' '+link, re.I) else
                'seed' if re.search(r'シーディング|seedlist', label+' '+link, re.I) else
                'entry' if re.search(r'参加チーム|出場チーム|エントリーリスト|entrylist', label+' '+link, re.I) else
                'schedule' if re.search(r'スケジュール|スケシュール|対戦表|組合せ|組み合わせ|schedule', label+' '+link, re.I) else 'info')
        documents.append({'url': link, 'label': label, 'kind': kind, 'gender': gender})
    return {'id': stable_id('e-', url), 'name': name, 'officialTitle': title, 'category': cat.group(1) if cat else '公認大会',
            'startDate': start, 'endDate': end, 'dateLabel': date_label, 'venue': venue,
            'cancelled': bool(re.search(r'開催中止|大会中止', title)), 'sourceUrl': url,
            'documents': documents, 'entries': [], 'entryStatus': 'unpublished'}


def parse_calendar(html, url, year):
    """JBV annual schedule: expand rowspans before identifying date and venue."""
    _, body = soup_body(html)
    events = []
    for table in body.select('table'):
        heading = table.find_previous('h2')
        category = heading.get_text(' ', strip=True) if heading else '年間予定'
        carried = {}
        for ri, tr in enumerate(table.select('tr')):
            cells, ci = {}, 0
            for index, (remaining, text) in list(carried.items()):
                cells[index] = text
                if remaining == 1:
                    del carried[index]
                else:
                    carried[index] = (remaining - 1, text)
            if tr.find('th'):
                continue
            for td in tr.find_all('td', recursive=False):
                while ci in cells:
                    ci += 1
                cells[ci] = td.get_text(' ', strip=True)
                if int(td.get('rowspan', 1)) > 1:
                    carried[ci] = (int(td['rowspan']) - 1, cells[ci])
                ci += 1
            date_col = next((i for i, value in sorted(cells.items()) if re.match(r'^\d{1,2}/\d{1,2}', value)), None)
            if date_col is None:
                continue
            label = cells[date_col]
            start, end = dates_from_label(label.split('※')[0], year)
            name = ' '.join(cells[i] for i in sorted(cells) if i < date_col)
            venue = cells.get(date_col+1, '')
            if not start or not name:
                continue
            category_short = 'BVT3' if 'アンダーエイジ' in category else 'BVT2' if 'サテライト' in category else 'JBVs' if 'JBVシリーズ' in category else 'JBVc' if 'チャレンジャー' in category else '大会'
            events.append({'id': stable_id('e-', url+'|'+name+'|'+start), 'name': name, 'officialTitle': name,
                           'category': category_short, 'startDate': start, 'endDate': end, 'dateLabel': label,
                           'venue': venue, 'cancelled': '中止' in label, 'sourceUrl': url,
                           'documents': [], 'entries': [], 'entryStatus': 'unpublished'})
    return events


def parse_jva_calendar(html, url, year):
    _, body = soup_body(html)
    events = []
    for dl in body.select('dl.is-beach_international'):
        dt, title = dl.find('dt'), dl.select_one('.schedule-contents-dl-title')
        if dt is None or title is None:
            continue
        label = dt.get_text(' ', strip=True)
        start, end = dates_from_label(label, year)
        if not start:
            continue
        a = title.find('a')
        name = title.get_text(' ', strip=True)
        source = safe_url(url, a['href']) if a else url
        venue = dl.select_one('.schedule-contents-dl-place')
        events.append({'id': stable_id('e-', source if a else source+'|'+name+'|'+start),
                       'name': name, 'officialTitle': name, 'category': '国際大会',
                       'startDate': start, 'endDate': end, 'dateLabel': label,
                       'venue': venue.get_text(' ', strip=True) if venue else '',
                       'cancelled': '中止' in name, 'sourceUrl': source, 'scheduleSourceUrl': url,
                       'documents': [], 'entries': [], 'entryStatus': 'unpublished'})
    return events


def parse_jva_teams(html, profiles):
    """JVA groups each actual pair in a separate m-playerList section.

    Never pair arbitrary adjacent names or use the overall national-team list
    as evidence of entry. Sex is resolved against already verified profiles.
    """
    _, body = soup_body(html)
    genders = {normalize(p['name']): p['gender'] for p in profiles}
    teams, problems = [], []
    for section in body.select('section.m-playerList'):
        names = [n.get_text(' ', strip=True) for n in section.select('.m-playerList-contents-article-data-name')]
        english_names = []
        for node in section.select('.m-playerList-contents-article-data-team'):
            roman = next(node.stripped_strings, '')
            if ',' in roman:
                surname, given = (part.strip() for part in roman.split(',', 1))
                english_names.append(f'{given} {surname.title()}')
            elif ' ' in roman:
                surname, given = roman.split(None, 1)
                english_names.append(f'{given.title()} {surname.title()}')
        if not names:
            continue
        heading = section.find_previous(['h3', 'h4'])
        heading_text = heading.get_text(' ', strip=True) if heading else ''
        heading_gender = 'women' if '女子' in heading_text else 'men' if '男子' in heading_text else None
        group_genders = {heading_gender} if heading_gender else {genders[normalize(n)] for n in names if normalize(n) in genders}
        if len(names) != 2 or len(group_genders) != 1:
            problems.append('JVAのペア区分・男女区分を確認してください: ' + ' / '.join(names))
            continue
        team = {'names': names, 'gender': group_genders.pop(), 'status': 'entered', 'number': len(teams)+1}
        if len(english_names) == 2:
            team['englishNames'] = english_names
        teams.append(team)
    if not teams and not problems:
        problems.append('JVAの出場メンバー欄を検出できません。未発表か形式変更かを確認してください')
    return (teams if not problems else []), problems


def parse_jva_final_standings(html, source_url):
    """Read explicitly labelled men's/women's final-ranking tables on JVA pages."""
    _, body = soup_body(html)
    results, problems = [], []
    for heading in body.select('h3, h4'):
        label = heading.get_text(' ', strip=True)
        if '最終順位' not in label:
            continue
        gender = 'women' if '女子' in label else 'men' if '男子' in label else None
        table = heading.find_next('table')
        if not gender or table is None:
            problems.append(f'JVA最終順位の区分・表を確認してください: {label}')
            continue
        for row in table.select('tbody tr'):
            cells = row.select('td')
            rank_match = re.match(r'^(\d+)位', cells[0].get_text(' ', strip=True)) if len(cells) >= 2 else None
            if not rank_match:
                problems.append(f'JVA最終順位の順位欄を確認してください: {row.get_text(" ", strip=True)}')
                continue
            rank_label = cells[0].get_text(' ', strip=True)
            team_text = cells[1].get_text(' ', strip=True)
            names_text = re.sub(r'（[^）]*）', '', team_text)
            names = [part.strip() for part in re.split(r'[/／]', names_text)]
            if len(names) != 2 or not all(names):
                problems.append(f'JVA最終順位の選手欄を確認してください: {team_text}')
                continue
            results.append({'names': names, 'gender': gender, 'status': 'completed',
                            'rank': int(rank_match.group(1)), 'resultLabel': rank_label,
                            'sourceUrl': source_url})
    if not results and not problems:
        problems.append('JVAの最終順位表を検出できません。未発表か形式変更かを確認してください')
    return (results if not problems else []), problems


def parse_volleyball_world_teams(html, gender, stage, source_url):
    """Return only official Volleyball World rows explicitly marked JPN."""
    soup = BeautifulSoup(html, 'html.parser')
    status = 'reserve' if stage == 'reserve' else 'entered'
    teams = []
    for row in soup.select('tr[data-team-country="JPN"]'):
        def first_text(cell):
            return next(cell.stripped_strings, '') if cell else ''

        names = [
            first_text(cell)
            for cell in (row.select_one('.player1'), row.select_one('.player2'))
            if first_text(cell)
        ]
        team_no = row.get('data-team-no')
        if len(names) != 2 or not team_no or not str(team_no).isdigit():
            raise ValueError('Volleyball WorldのJPNチーム表を解析できません')
        teams.append({
            'names': names,
            'gender': gender,
            'status': status,
            'internationalStage': stage,
            'externalTeamId': int(team_no),
            'sourceUrl': source_url,
        })
    return teams


def parse_volleyball_world_match(html, source_url):
    """Parse one public official match page; foreign players remain plain text."""
    soup = BeautifulSoup(html, 'html.parser')
    header = soup.select_one('.vbw-match-header[data-match-no]')
    if not header:
        raise ValueError('Volleyball Worldの公式試合情報を確認できません')

    def team(selector):
        node = header.select_one(selector)
        if not node:
            raise ValueError('公式試合ページの対戦チームを解析できません')
        names = []
        for name in node.select('.vbw-mu__team__player-wrap .vbw-mu__team__name'):
            if 'vbw-mu__team__name--abbr' not in name.get('class', []):
                value = name.get_text(' ', strip=True)
                if value:
                    names.append(value)
        flag = node.select_one('.vbw-mu__team__logo img[src]')
        code = None
        if flag:
            match = re.search(r'flag_([a-z]{3})(?:\b|$)', flag['src'], re.I)
            code = match.group(1).upper() if match else None
        if not names or not code:
            raise ValueError('公式試合ページの選手名または国コードを解析できません')
        return {'names': names, 'countryCode': code}

    home, away = team('.vbw-mu__team--home'), team('.vbw-mu__team--away')
    if home['countryCode'] != 'JPN' and away['countryCode'] != 'JPN':
        raise ValueError('日本チームが関係しない試合です')
    sets = []
    for result in header.select('.vbw-mu__sets--result:not(.hidden)'):
        a, b = result.select_one('.vbw-mu__pointA'), result.select_one('.vbw-mu__pointB')
        if a and b and a.get_text(strip=True).isdigit() and b.get_text(strip=True).isdigit():
            sets.append([int(a.get_text(strip=True)), int(b.get_text(strip=True))])
    score_a, score_b = header.select_one('.vbw-mu__score--home'), header.select_one('.vbw-mu__score--away')
    match_node = header.select_one('.vbw-mu--match')
    status_class = ' '.join(header.get('class', [])) + ' ' + ' '.join(match_node.get('class', []) if match_node else [])
    completed = 'finished' in status_class or bool(sets)
    info = header.select_one('.vbw-mu__data-info')
    return {
        'id': f'vw-{header["data-match-no"]}',
        'dateTimeUtc': header.get('data-date'),
        'status': 'completed' if completed else 'scheduled',
        'label': info.get_text(' ', strip=True) if info else '',
        'home': home,
        'away': away,
        'score': [int(score_a.get_text(strip=True)), int(score_b.get_text(strip=True))]
                 if score_a and score_b and score_a.get_text(strip=True).isdigit() and score_b.get_text(strip=True).isdigit()
                 else None,
        'sets': sets,
        'sourceUrl': source_url,
    }


def parse_volleyball_world_final_standings(html, gender, source_url):
    """Read JPN rows from the official final standings table."""
    if isinstance(html, bytes):
        html = html.decode('utf-8', errors='replace')
    tables = re.findall(r'<table\b[^>]*class=["\'][^"\']*vbw-o-table[^"\']*["\'][^>]*>.*?</table>',
                        html, re.I | re.S)
    if not tables:
        raise ValueError('Volleyball Worldの公式最終順位表を確認できません')
    results = []
    # The source intentionally omits many closing tags. Split raw rows before
    # parsing so one row cannot absorb every row that follows it.
    raw_rows = re.findall(r'<tr\b[^>]*>.*?(?=<tr\b|</table>)', tables[-1], re.I | re.S)
    for raw_row in raw_rows:
        row = BeautifulSoup(f'<table>{raw_row}</table>', 'html.parser').select_one('tr')
        flag = row.select_one('img[src*="flag_jpn"]')
        team_link = row.select_one(f'a[href*="/teams/{gender}/"][href*="/schedule"]')
        if not flag:
            continue
        team_match = re.search(rf'/teams/{gender}/(\d+)/schedule', team_link.get('href', '')) if team_link else None
        team_name = row.select_one('.vbw-mu__team__name:not(.vbw-mu__team__name--abbr)')
        team_label = team_name.get_text(' ', strip=True) if team_name else ''
        position = row.select_one('.position')
        rank_text = position.get_text(strip=True) if position else ''
        rank_match = re.search(r'(\d+)$', ' '.join(row.get('class', [])))
        rank = int(rank_text) if rank_text.isdigit() else int(rank_match.group(1)) if rank_match else None
        if (not team_match and not team_label) or not rank:
            raise ValueError('Volleyball WorldのJPN最終順位を解析できません')
        results.append({'externalTeamId': int(team_match.group(1)) if team_match else None,
                        'teamLabel': team_label, 'gender': gender,
                        'rank': rank, 'sourceUrl': source_url})
    return results


def discover_volleyball_world_japan_match_urls(html, source_url):
    """Find official individual match pages whose official card includes JPN."""
    soup = BeautifulSoup(html, 'html.parser')
    urls = []
    for link in soup.select('a.vbw-matches--matchcenter-btn[href*="/schedule/"]'):
        card = link.find_parent(class_='vbw-mu--match')
        if not card or not card.select_one('img[src*="flag_jpn"]'):
            continue
        url = safe_url(source_url, link.get('href', '')).split('?', 1)[0]
        if re.search(r'/schedule/\d+/?$', url):
            urls.append(url)
    return list(dict.fromkeys(urls))



def parse_mixed_seedlist(data):
    """Read an official BVT3 seed list with separate men's and women's tables."""
    teams, problems, seen = [], [], set()
    division = None
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pageno, page in enumerate(pdf.pages, 1):
            if not (page.extract_text() or '').strip():
                problems.append(f'{pageno}ページ: 文字データなし')
                continue
            for table in page.extract_tables():
                for row in table:
                    if len(row) != 8:
                        continue
                    heading = normalize(row[0] or '')
                    if heading in ('男子の部', '女子の部'):
                        division = 'men' if heading.startswith('男子') else 'women'
                        continue
                    if not re.fullmatch(r'\d{1,3}', heading):
                        continue
                    names = [re.sub(r'\s+', ' ', row[i] or '').strip() for i in (1, 4)]
                    if (not division or not all(names) or
                            not all(re.fullmatch(r'[\d,]+', (row[i] or '').strip()) for i in (3, 6, 7))):
                        problems.append(f'{pageno}ページ: シード{heading}の選手・ポイント欄を確認してください')
                        continue
                    key = (division, *(normalize(name) for name in names))
                    if key in seen:
                        continue  # Identical pair is printed twice in some official lists.
                    seen.add(key)
                    teams.append({'names': names, 'gender': division, 'status': 'entered',
                                  'number': int(heading), 'page': pageno})
    if {team['gender'] for team in teams} != {'men', 'women'}:
        problems.append('男女両方のシーディング表を確認できません')
    return (teams if not problems else []), problems


def parse_registration_roster(data, gender, event_label):
    """Read the public JBV entry-status display, excluding conflicting pair registrations."""
    soup = BeautifulSoup(data, 'html.parser')
    option = soup.select_one('select[name="gname"] option[selected]')
    selected = soup.select_one('input[name="Player1_Sex"][checked]')
    table = soup.select_one('table.formbox3')
    sex = '女' if gender == 'women' else '男'
    if (not option or normalize(option.get_text(' ', strip=True)) != normalize(event_label)
            or not selected or selected.get('value') != sex or not table):
        raise ValueError('公式エントリー表示の大会名・性別・表を確認できません')
    headings = [cell.get_text(' ', strip=True) for cell in table.select('tr:first-child th')]
    if headings != ['選手1', '所属', '選手2', '所属', '登録日']:
        raise ValueError('公式エントリー表の列構成が変わりました')
    pairs, problems = {}, []
    for row in table.select('tr')[1:]:
        cells = row.find_all('td', recursive=False)
        if len(cells) == 1 and cells[0].get('colspan') == '5':
            continue  # Unnamed underage / wild-card placeholders are not players.
        if len(cells) != 5:
            problems.append('予期しないエントリー行があります')
            continue
        names = [re.sub(r'\s+', ' ', cells[i].get_text(' ', strip=True)).strip() for i in (0, 2)]
        date_text = cells[4].get_text(' ', strip=True)
        try:
            date.fromisoformat(date_text)
        except ValueError:
            problems.append('登録日の形式が不明な行があります')
            continue
        if not all(names) or normalize(names[0]) == normalize(names[1]):
            problems.append('選手名が空欄または重複する行があります')
            continue
        key = tuple(sorted(normalize(name) for name in names))
        if key not in pairs or date_text >= pairs[key][0]:
            pairs[key] = (date_text, names)
    partners = {}
    for key in pairs:
        for person in key:
            partners.setdefault(person, set()).add(key)
    ambiguous = {person for person, teams in partners.items() if len(teams) > 1}
    if ambiguous:
        problems.append(f'異なるペアで重複する選手が{len(ambiguous)}人。該当組を保留')
    teams = [{'names': names, 'gender': gender, 'status': 'entered'}
             for _, names in pairs.values()
             if not any(normalize(name) in ambiguous for name in names)]
    if not teams:
        raise ValueError('公開可能なエントリー組がありません')
    return teams, problems


def parse_mixed_status_roster(data):
    """Read a two-gender entry list with explicit confirmed/reserve/cancelled rows."""
    teams, problems = [], []
    division = None
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pageno, page in enumerate(pdf.pages, 1):
            if not (page.extract_text() or '').strip():
                problems.append(f'{pageno}ページ: 文字データなし')
                continue
            for table in page.extract_tables():
                for row in table:
                    if len(row) != 7:
                        continue
                    heading = normalize(row[0] or '')
                    if heading in ('男子の部', '女子の部'):
                        division = 'men' if heading.startswith('男子') else 'women'
                        continue
                    if not re.fullmatch(r'\d{1,3}', heading):
                        continue
                    state = normalize(row[1] or '')
                    if state not in ('参加確定', '補欠', 'キャンセル') or not division:
                        problems.append(f'{pageno}ページ: エントリー{heading}の状態を確認してください')
                        continue
                    names = [re.sub(r'\s+', ' ', row[i] or '').strip() for i in (2, 4)]
                    if not any(names) or state == 'キャンセル':
                        continue
                    if not all(names):
                        problems.append(f'{pageno}ページ: エントリー{heading}の選手名を確認してください')
                        continue
                    teams.append({'names': names, 'gender': division,
                                  'status': 'reserve' if state == '補欠' else 'entered',
                                  'number': int(heading), 'page': pageno})
    if {team['gender'] for team in teams} != {'men', 'women'}:
        problems.append('男女両方のエントリー表を確認できません')
    return (teams if not problems else []), problems


def parse_roster(data, gender):
    """Read ruled two-player JBV tables by columns; ignore bracket-only pages."""
    teams, issues = [], []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pageno, page in enumerate(pdf.pages, 1):
            text = page.extract_text() or ''
            if len(text.strip()) < 20:
                issues.append(f'{pageno}ページ: 文字データなし（画像PDF。OCR・目視確認が必要）')
                continue
            for table in page.extract_tables():
                # Roster continuation pages can have no header, but retain 5 columns.
                for row in table:
                    if len(row) != 5 or not row[0] or not row[1]:
                        continue
                    marker = unicodedata.normalize('NFKC', row[0])
                    if not re.match(r'^\d{1,3}(?:\s|$)', marker):
                        continue
                    names = [re.sub(r'\s+', ' ', n).strip() for n in row[1].splitlines() if n.strip()]
                    # A long katakana given name can wrap onto its own PDF line.
                    # Only repair the unambiguous case where the other player's
                    # surname/given-name separator is still present.
                    if len(names) == 3:
                        unseparated = [i for i, name in enumerate(names) if ' ' not in name]
                        if len(unseparated) == 2 and unseparated[1] == unseparated[0] + 1:
                            start = unseparated[0]
                            names = names[:start] + [' '.join(names[start:start + 2])] + names[start + 2:]
                    if len(names) != 2 or any(re.search(r'\d|勝者|敗者|氏名|チーム', n) for n in names):
                        issues.append(f'{pageno}ページ: チーム{marker}の氏名欄を確認してください')
                        continue
                    if not row[3] or not re.fullmatch(r'[\d\s,]+', row[3]):
                        continue
                    status = 'reserve' if '補欠' in marker else 'entered'
                    if re.search(r'取消|欠場|棄権', marker):
                        status = 'withdrawn'
                    teams.append({'names': names, 'gender': gender, 'status': status,
                                  'number': int(re.match(r'\d+', marker)[0]), 'page': pageno})
    seen = set()
    for team in teams:
        key = tuple(normalize(n) for n in team['names'])
        if key in seen:
            issues.append('同一ペアが複数行にあります')
        seen.add(key)
    if not teams:
        issues.append('対応する2人制の名簿テーブルがありません。公式資料で確認してください')
    # Reject the whole roster on any ambiguity: no silent partial publication.
    return (teams if not issues else []), issues


def parse_individual_roster(data, gender):
    """Read an explicitly labelled JBV single-player entry list, including reserves."""
    entries, issues = [], []
    expected_division = '男子の部' if gender == 'men' else '女子の部'
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pageno, page in enumerate(pdf.pages, 1):
            text = page.extract_text() or ''
            if not any(label in text for label in ('参加選手リスト', 'シーディングリスト')) or expected_division not in text:
                issues.append(f'{pageno}ページ: 個人戦の参加選手・男女区分を確認してください')
                continue
            tables = page.extract_tables()
            if len(tables) != 1 or len(tables[0]) < 3 or tables[0][1][:2] != ['NO', '選手名']:
                issues.append(f'{pageno}ページ: 個人戦名簿の表形式を確認してください')
                continue
            for row in tables[0][2:]:
                if len(row) < 2:
                    issues.append(f'{pageno}ページ: 個人戦名簿の行を確認してください')
                    continue
                marker = unicodedata.normalize('NFKC', (row[0] or '').strip())
                name = re.sub(r'\s+', ' ', row[1] or '').strip()
                if marker != '補欠' and not re.fullmatch(r'\d{1,3}', marker):
                    issues.append(f'{pageno}ページ: 個人戦名簿の番号を確認してください: {marker}')
                    continue
                if not name or re.search(r'\d|氏名|選手名', name):
                    issues.append(f'{pageno}ページ: 個人戦名簿の選手名を確認してください: {marker}')
                    continue
                entry = {'names': [name], 'gender': gender,
                         'status': 'reserve' if marker == '補欠' else 'entered', 'page': pageno}
                if marker != '補欠':
                    entry['number'] = int(marker)
                entries.append(entry)
    numbers = sorted(entry['number'] for entry in entries if entry['status'] == 'entered')
    if numbers != list(range(1, len(numbers) + 1)):
        issues.append('個人戦名簿の確定選手番号が連続していません')
    names = [normalize(entry['names'][0]) for entry in entries]
    if len(names) != len(set(names)):
        issues.append('個人戦名簿に同一選手が複数行あります')
    if not entries:
        issues.append('個人戦の参加選手を確認できません')
    return (entries if not issues else []), issues
