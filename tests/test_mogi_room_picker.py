"""Saved-room picker labels and permission checks without a Discord connection."""
import importlib.util
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to check saved-room picker')
class MogiRoomPickerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from v2.mogi_room_picker import MogiRoomPicker

        self.eligible = True
        self.choose = AsyncMock()
        self.rooms = [
            {'id': 48291, 'state': 'playing', 'team_size': 2, 'handed_off_at': 0,
             'players': [{'name': 'Beltran900'}, {'name': 'れい'}, {'name': 'Third'}]},
            {'id': 48292, 'state': 'closed', 'team_size': 1, 'handed_off_at': 3600,
             'players': [{'name': '🚗' * 32}, {'name': '🗻' * 32}]},
        ]
        self.view = MogiRoomPicker(21, self.rooms, allowed=lambda _: self.eligible, choose=self.choose)
        self.addCleanup(self.view.stop)
        self.interaction = SimpleNamespace(
            user=SimpleNamespace(id=21),
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def test_picker_uses_format_time_and_names_without_visible_room_ids(self):
        first, second = self.view.select.options
        self.assertEqual(first.label, '2v2 · Jan 01, 00:00 UTC')
        self.assertEqual(first.description, 'Racing · Beltran900, れい and 1 more')
        self.assertEqual(second.label, 'FFA · Jan 01, 01:00 UTC')
        self.assertTrue(second.description.startswith('Finished · '))
        self.assertLessEqual(len(second.description.encode('utf-16-le')) // 2, 100)
        self.assertNotIn(str(self.rooms[0]['id']), first.label + first.description)
        self.assertNotEqual(str(self.rooms[0]['id']), first.value)

        await self.select(first.value)
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        self.choose.assert_awaited_once_with(self.interaction, self.rooms[0]['id'])

    async def select(self, value):
        with patch.object(type(self.view.select), 'values', new_callable=PropertyMock,
                          return_value=[value]):
            await self.view.select.callback(self.interaction)

    async def test_selection_rechecks_actor_access_and_rejects_unknown_values(self):
        value = self.view.select.options[0].value
        self.interaction.user.id = 22
        await self.select(value)
        self.interaction.response.send_message.assert_awaited_once()
        self.assertTrue(self.interaction.response.send_message.await_args.kwargs['ephemeral'])

        self.interaction.user.id = 21
        self.eligible = False
        await self.select(value)
        self.choose.assert_not_awaited()
        self.interaction.response.defer.assert_not_awaited()

        self.eligible = True
        await self.select('invalid')
        self.choose.assert_not_awaited()
        self.interaction.followup.send.assert_awaited_once()
        self.assertTrue(self.interaction.followup.send.await_args.kwargs['ephemeral'])
