import unittest

from scripts.parsers import parse_registration_roster


LABEL = 'JBVチャレンジャーシリーズ2026川崎大会第6戦 - エントリー'


def display(rows, sex='女', label=LABEL):
    body = ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows)
    return (f'<select name="gname"><option selected value="g1">{label}</option></select>'
            f'<input name="Player1_Sex" value="{sex}" checked>'
            '<table class="formbox3"><tr><th>選手1</th><th>所属</th><th>選手2</th>'
            f'<th>所属</th><th>登録日</th></tr>{body}</table>').encode()


class RegistrationRosterTests(unittest.TestCase):
    def test_deduplicates_pairs_and_holds_conflicting_partners(self):
        rows = [
            ('酒井 春海', '', '櫻井 いづみ', '', '2026-12-07'),
            ('酒井 春海', '', '櫻井 いづみ', '', '2026-12-08'),
            ('荘司 陽香梨', '', '山口 佳恵', '', '2026-12-07'),
            ('荘司 陽香梨', '', '山田 まひろ', '', '2026-12-08'),
        ]
        teams, problems = parse_registration_roster(display(rows), 'women', LABEL)
        self.assertEqual([team['names'] for team in teams], [['酒井 春海', '櫻井 いづみ']])
        self.assertIn('重複', problems[0])

    def test_rejects_wrong_event_or_gender(self):
        rows = [('酒井 春海', '', '櫻井 いづみ', '', '2026-12-07')]
        with self.assertRaises(ValueError):
            parse_registration_roster(display(rows, label='別大会'), 'women', LABEL)
        with self.assertRaises(ValueError):
            parse_registration_roster(display(rows, sex='男'), 'women', LABEL)


if __name__ == '__main__':
    unittest.main()
