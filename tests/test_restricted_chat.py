"""Check chat moderation against message metadata and faked Discord API calls."""

import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock


class MetadataOnlyMessage(SimpleNamespace):
    @property
    def content(self):
        raise AssertionError('Restricted chat must not inspect message contents')

    @property
    def clean_content(self):
        raise AssertionError('Restricted chat must not inspect message contents')


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord for restricted chat tests')
class RestrictedChatTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord
        from v2.restricted_chat import RestrictedChat

        self.discord = discord
        self.guild = SimpleNamespace(id=100)
        self.restricted_role = SimpleNamespace(id=400)
        self.role = SimpleNamespace(id=401)
        self.member = SimpleNamespace(id=101, bot=False, roles=[self.role,self.restricted_role])
        self.moderation = RestrictedChat(self.guild.id, self.restricted_role.id)

    def message(self, **changes):
        values = dict(id=123, guild=self.guild, channel=SimpleNamespace(id=200, guild=self.guild),
                      author=self.member, webhook_id=None, type=self.discord.MessageType.default,
                      delete=AsyncMock(), reply=AsyncMock())
        values.update(changes)
        return MetadataOnlyMessage(**values)

    async def test_deletes_restricted_chat_and_thread_replies_without_reading_text(self):
        thread = Mock(spec=self.discord.Thread)
        thread.id, thread.guild = 201, self.guild
        for message in (self.message(), self.message(channel=thread, type=self.discord.MessageType.reply)):
            self.assertTrue(await self.moderation.handle(message))
            message.delete.assert_awaited_once()
            message.reply.assert_not_awaited()

    async def test_does_not_delete_messages_outside_the_role_and_guild_scope(self):
        types = self.discord.MessageType
        for label, changes in (
            ('DM', {'guild':None}),
            ('other guild', {'guild':SimpleNamespace(id=999)}),
            ('unrestricted member', {'author':SimpleNamespace(id=101, bot=False, roles=[self.role])}),
            ('user rather than a guild member', {'author':SimpleNamespace(id=101, bot=False)}),
            ('bot with role', {'author':SimpleNamespace(id=101, bot=True, roles=[self.restricted_role])}),
            ('webhook', {'webhook_id':900}),
            ('system message', {'type':types.pins_add}),
            ('slash response', {'type':types.application_command}),
            ('context-menu response', {'type':types.context_menu_command}),
        ):
            with self.subTest(message=label):
                message = self.message(**changes)
                self.assertFalse(await self.moderation.handle(message))
                message.delete.assert_not_awaited()
                message.reply.assert_not_awaited()

    async def test_already_deleted_or_failed_messages_still_do_not_count_as_chat(self):
        message = self.message()
        not_found = self.discord.NotFound(SimpleNamespace(status=404, reason='Not Found'),
                                          {'code':10008, 'message':'Unknown Message'})
        denied = self.discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'),
                                        {'code':50013, 'message':'Sensitive API response details'})
        message.delete.side_effect = [not_found, denied, denied]
        with self.assertNoLogs('v2.restricted_chat', level='WARNING'):
            self.assertTrue(await self.moderation.handle(message))
        with self.assertLogs('v2.restricted_chat', level='WARNING') as failure:
            self.assertTrue(await self.moderation.handle(message))
            self.assertTrue(await self.moderation.handle(message))
        self.assertEqual(len(failure.output),1)
        self.assertNotIn('Sensitive API response details', failure.output[0])
        self.assertEqual(message.delete.await_count,3)
        message.reply.assert_not_awaited()
