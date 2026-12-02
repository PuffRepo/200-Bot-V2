"""Known-optimum fixtures for the pure 12-player team partitioner."""
import unittest

from v2.mogi_balance import balanced_teams


class MogiBalanceTest(unittest.TestCase):
    roster = [71,47,93,10,29,33,58,40,83,6,61,4]

    def check_partition(self, size, values):
        ratings = dict(zip(self.roster,values))
        teams = balanced_teams(self.roster,size,ratings)
        self.assertTrue(all(len(team)==size for team in teams))
        self.assertCountEqual([player for team in teams for player in team],self.roster)
        self.assertTrue(all(team==sorted(team,key=self.roster.index) for team in teams))
        return teams,sorted(sum(ratings[player] for player in team) for team in teams)

    def test_exact_spread_optima_for_every_team_size(self):
        # The 2v2/3v3 totals aren't divisible by the number of teams. These
        # fixtures attain the smallest possible nonzero integer spread.
        for size,values,expected in [
            (2,[1001,*range(1010,1111,10)],[2110]*5+[2111]),
            (3,list(range(1000,1012)),[3016,3016,3017,3017]),
            (4,list(range(1000,1012)),[4022,4022,4022]),
        ]:
            with self.subTest(team_size=size):
                _,totals = self.check_partition(size,values)
                self.assertEqual(totals,expected)

    def test_equal_spread_prefers_smaller_variance_then_shuffled_order(self):
        # Player at index 3 cannot be in a 3040-total team: no remaining pair
        # adds 2040. With integer mean 3040, the best spread is therefore 2.
        # (3039,3039,3041,3041) also attains 2, but has larger variance.
        values = [1000+x for x in (4,14,6,0,8,25,11,21,8,30,13,20)]
        teams,totals = self.check_partition(3,values)
        self.assertEqual(totals,[3039,3040,3040,3041])
        self.assertEqual(teams,[[self.roster[i] for i in group] for group in
                                [(0,2,9),(1,3,5),(4,6,7),(8,10,11)]])

    def test_equal_mmr_does_not_rearrange_the_shuffle(self):
        for size in (2,3,4):
            with self.subTest(team_size=size):
                teams,_ = self.check_partition(size,[6400]*12)
                self.assertEqual(teams,[self.roster[index:index+size]
                                        for index in range(0,12,size)])

    def test_ffa_keeps_the_given_order_without_looking_up_mmr(self):
        self.assertEqual(balanced_teams(self.roster,1,{}),[[player] for player in self.roster])

    def test_rejects_unsupported_or_non_room_team_partitions(self):
        with self.assertRaises(ValueError):
            balanced_teams(self.roster,6,{})
        with self.assertRaises(ValueError):
            balanced_teams(self.roster[:-1],3,{})
