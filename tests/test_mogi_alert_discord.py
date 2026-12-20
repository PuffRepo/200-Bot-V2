import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to test Mogi alert commands')
class MogiAlertDiscordTest(unittest.IsolatedAsyncioTestCase):
    async def test_watch_and_cancel_are_private_and_channel_scoped(self):
        import discord
        from v2.mogi_alert_discord import register_mogi_alerts

        bot = discord.Bot(intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        alerts = SimpleNamespace(subscribe=Mock(return_value=123456), unsubscribe=Mock(return_value=True))
        watch, cancel = register_mogi_alerts(bot, alerts, 1, {2: {}}, lambda p: p.loungeless)
        actor = SimpleNamespace(id=3, loungeless=False)
        ctx = SimpleNamespace(guild_id=1, channel_id=2, author=actor, respond=AsyncMock(),
                              defer=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()))

        await watch.callback(ctx)
        alerts.subscribe.assert_called_once_with(2, 3, 10)
        self.assertIn('one DM', ctx.followup.send.await_args.args[0])
        self.assertTrue(ctx.followup.send.await_args.kwargs['ephemeral'])
        actor.loungeless = True
        await watch.callback(ctx, 5)
        self.assertIn('Loungeless', ctx.respond.await_args.args[0])
        self.assertEqual(alerts.subscribe.call_count, 1)

        # An opt-out can still be processed by a member with a restriction.
        await cancel.callback(ctx)
        alerts.unsubscribe.assert_called_once_with(2, 3)
        self.assertTrue(ctx.followup.send.await_args.kwargs['ephemeral'])
        ctx.channel_id = 99
        await cancel.callback(ctx)
        self.assertEqual(alerts.unsubscribe.call_count, 1)
        self.assertTrue(ctx.respond.await_args.kwargs['ephemeral'])

    async def test_delivery_uses_dm_only_after_current_tier_access_and_claim(self):
        import discord
        from v2.mogi_alert_discord import deliver_mogi_alert

        class TextChannel:
            id = 2

        channel = TextChannel()
        member = SimpleNamespace(id=3, bot=False, loungeless=False, send=AsyncMock())
        guild = SimpleNamespace(id=1, get_channel=Mock(return_value=channel),
                                fetch_member=AsyncMock(return_value=member))
        channel.guild = member.guild = guild
        channel.permissions_for = Mock(return_value=SimpleNamespace(view_channel=True))
        bot = SimpleNamespace(get_guild=Mock(return_value=guild))
        alerts = SimpleNamespace(claim=Mock(return_value=10), finish=Mock(return_value=True))
        alert = SimpleNamespace(channel_id=2, user_id=3)

        async def deliver():
            with patch.object(discord, 'TextChannel', TextChannel):
                await deliver_mogi_alert(bot, alerts, 1, {2: {}}, lambda p: p.loungeless, alert)

        await deliver()
        self.assertIn('10/12', member.send.await_args.args[0])
        self.assertIn('https://discord.com/channels/1/2', member.send.await_args.args[0])
        self.assertEqual(member.send.await_args.kwargs['allowed_mentions'].to_dict(), {'parse': []})
        alerts.finish.assert_called_once_with(alert)

        member.send.reset_mock()
        alerts.finish.reset_mock()
        alerts.claim.return_value = None
        await deliver()
        member.send.assert_not_awaited()
        alerts.finish.assert_not_called()

        alerts.claim.return_value = 10
        alerts.finish.return_value = False
        await deliver()
        member.send.assert_not_awaited()
        alerts.finish.assert_called_once_with(alert)

        alerts.claim.reset_mock()
        alerts.finish.reset_mock()
        alerts.finish.return_value = True
        channel.permissions_for.return_value.view_channel = False
        await deliver()
        alerts.claim.assert_not_called()
        member.send.assert_not_awaited()
        alerts.finish.assert_called_once_with(alert)

        alerts.finish.reset_mock()
        channel.permissions_for.return_value.view_channel = True
        alerts.claim.return_value = 12
        member.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'DMs closed')
        await deliver()
        self.assertIn('The lineup is full', member.send.await_args.args[0])
        alerts.finish.assert_called_once_with(alert)

        alerts.finish.reset_mock()
        member.send.side_effect = discord.HTTPException(SimpleNamespace(status=503, reason='Unavailable'), 'Retry')
        await deliver()
        alerts.finish.assert_called_once_with(alert)

        alerts.finish.reset_mock()
        guild.fetch_member.side_effect = member.send.side_effect
        await deliver()
        alerts.finish.assert_called_once_with(alert, retry=True)
