import unittest
from api.lr_access import lr_in_range, user_can_access_lr, next_assigned_lr


class LRRangeTest(unittest.TestCase):
    def test_inclusive_bounds(self):
        for number in ['BLR-2026-1010', 'BLR 2026-1015', 'BLR-2026-1020']:
            self.assertTrue(lr_in_range(number, 'BLR-2026-1010', 'BLR-2026-1020'))
        for number in ['BLR-2026-1009', 'BLR-2026-1021', 'BLR-2025-1015']:
            self.assertFalse(lr_in_range(number, 'BLR-2026-1010', 'BLR-2026-1020'))

    def test_numeric_and_invalid_bounds(self):
        self.assertTrue(lr_in_range('BLR-2026-1015', '1010', '1020'))
        for first,last in [('', ''), ('bad','1020'), ('1020','1010'), ('1010','BLR-2026-1020')]:
            self.assertFalse(lr_in_range('BLR-2026-1015',first,last))

    def test_roles_and_next_number(self):
        admin={'role':'admin'}
        self.assertTrue(user_can_access_lr(admin,'anything'))
        for role in ['editor','visitor']:
            user={'role':role,'lr_from':'1010','lr_to':'1020'}
            self.assertTrue(user_can_access_lr(user,'BLR-2026-1010'))
            self.assertFalse(user_can_access_lr(user,'BLR-2026-1021'))
            self.assertFalse(user_can_access_lr({'role':role},'BLR-2026-1010'))
            self.assertEqual(next_assigned_lr(user,['BLR-2026-5000'],2026),'BLR-2026-1010')
            self.assertEqual(next_assigned_lr(user,['BLR-2026-1014','BLR-2026-5000'],2026),'BLR-2026-1015')
            self.assertIsNone(next_assigned_lr(user,['BLR-2026-1020'],2026))
        user={'role':'editor','lr_from':'BLR-2026-1010','lr_to':'BLR-2026-1020'}
        self.assertEqual(next_assigned_lr(user,[],2026),'BLR-2026-1010')
        self.assertIsNone(next_assigned_lr({'role':'editor','lr_from':'bad','lr_to':'1020'},[],2026))


if __name__ == '__main__':unittest.main()
