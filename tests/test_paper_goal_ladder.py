import sqlite3
import unittest

import poly_multi_asset_bot as bot


class PaperGoalLadderTests(unittest.TestCase):
    def make_db(self, cash, goal=1000.0, open_positions=0):
        c = sqlite3.connect(':memory:')
        c.row_factory = sqlite3.Row
        c.execute('CREATE TABLE bot_state(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        c.execute('CREATE TABLE calls(status TEXT NOT NULL)')
        for key, value in {
            'paper_starting_bankroll': '20',
            'paper_goal_usd': str(goal),
            'paper_cash': str(cash),
            'paper_goal_milestones_completed': '0',
        }.items():
            c.execute('INSERT INTO bot_state(key,value) VALUES(?,?)', (key, value))
        for _ in range(open_positions):
            c.execute("INSERT INTO calls(status) VALUES('OPEN')")
        c.commit()
        return c

    def test_first_milestone_advances_to_two_thousand(self):
        goal, count = bot.advance_paper_goal(self.make_db(1000))
        self.assertEqual((goal, count), (2000, 1))

    def test_multiple_milestones_advance_in_one_settlement(self):
        goal, count = bot.advance_paper_goal(self.make_db(3050))
        self.assertEqual((goal, count), (4000, 3))

    def test_open_positions_prevent_premature_milestone(self):
        goal, count = bot.advance_paper_goal(self.make_db(1000, open_positions=1))
        self.assertEqual((goal, count), (1000, 0))

    def test_balance_below_target_does_not_advance(self):
        goal, count = bot.advance_paper_goal(self.make_db(999.99))
        self.assertEqual((goal, count), (1000, 0))


if __name__ == '__main__':
    unittest.main()
