import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to test Mogi alert commands')
class MogiAlertDiscordTest(unittest.IsolatedAsyncioTestCase):
    async def test_watch_cancel_and_list_are_private_and_channel_scoped(self):
        import discord
        from v2.mogi_alert_discord import register_mogi_alerts

        bot = discord.Bot(intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        alerts = SimpleNamespace(subscribe=Mock(return_value=123456), unsubscribe=Mock(return_value=True),
                                 subscriptions=Mock(return_value=[SimpleNamespace(user_id=3,player_count=None),
                                                                  SimpleNamespace(user_id=4,player_count=6)]))
        watch,cancel,listing = register_mogi_alerts(bot,alerts,1,{2: {}},lambda p:p.loungeless)
        actor = SimpleNamespace(id=3,loungeless=False)
        ctx = SimpleNamespace(guild_id=1,channel_id=2,author=actor,respond=AsyncMock(),
                              defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))

        self.assertFalse(watch.options[0].required)
        await watch.callback(ctx)
        alerts.subscribe.assert_called_once_with(2,3,None)
        self.assertIn('next queue opens',ctx.followup.send.await_args.args[0])
        self.assertTrue(ctx.followup.send.await_args.kwargs['ephemeral'])
        await watch.callback(ctx,6)
        alerts.subscribe.assert_called_with(2,3,6)
        self.assertIn('**6** players',ctx.followup.send.await_args.args[0])

        await listing.callback(ctx)
        alerts.subscriptions.assert_called_once_with(2)
        text = ctx.followup.send.await_args.args[0]
        self.assertIn('<@3> — next queue opening',text)
        self.assertIn('<@4> — 6 players',text)
        self.assertTrue(ctx.followup.send.await_args.kwargs['ephemeral'])
        self.assertEqual(ctx.followup.send.await_args.kwargs['allowed_mentions'].to_dict(),{'parse':[]})

        actor.loungeless = True
        await watch.callback(ctx,5)
        self.assertIn('Loungeless',ctx.respond.await_args.args[0])
        self.assertEqual(alerts.subscribe.call_count,2)
        # Opt-out still works if a member acquired a restriction.
        await cancel.callback(ctx)
        alerts.unsubscribe.assert_called_once_with(2,3)
        self.assertTrue(ctx.followup.send.await_args.kwargs['ephemeral'])
        ctx.channel_id = 99
        await listing.callback(ctx)
        self.assertEqual(alerts.subscriptions.call_count,1)
        self.assertTrue(ctx.respond.await_args.kwargs['ephemeral'])

    async def test_batches_tag_only_eligible_and_unconsumed_users_in_their_tier(self):
        import discord
        from v2.mogi_alert_discord import deliver_mogi_alerts

        class TextChannel:
            id = 2

        channel = TextChannel()
        members = {uid:SimpleNamespace(id=uid,bot=False,loungeless=uid==5,send=AsyncMock()) for uid in range(3,9)}
        guild = SimpleNamespace(id=1,get_channel=Mock(return_value=channel),
                                fetch_member=AsyncMock(side_effect=lambda uid:members[uid]))
        channel.guild,channel.send = guild,AsyncMock()
        for member in members.values():member.guild=guild
        channel.permissions_for = Mock(side_effect=lambda m:SimpleNamespace(view_channel=m.id!=6))
        bot = SimpleNamespace(get_guild=Mock(return_value=guild))
        counts = {3:0,4:10,7:None}
        alerts = SimpleNamespace(consume=Mock(side_effect=lambda alert:counts[alert.user_id]), finish=Mock())
        batch = [SimpleNamespace(channel_id=2,user_id=uid,player_count=10 if uid==4 else None) for uid in (3,4,5,6,7)]
        batch.append(SimpleNamespace(channel_id=99,user_id=8,player_count=None))

        async def deliver():
            with patch.object(discord,'TextChannel',TextChannel):
                await deliver_mogi_alerts(bot,alerts,1,{2:{}},lambda p:p.loungeless,batch)

        await deliver()
        channel.send.assert_awaited_once()
        args,kwargs=channel.send.await_args
        self.assertIn('A new Mogi queue is open!** <@3>',args[0])
        self.assertIn('reached 10 players.** <@4>',args[0])
        self.assertEqual(kwargs['allowed_mentions'].to_dict(),{'parse':[],'users':[3,4]})
        self.assertEqual({call.args[0].user_id for call in alerts.consume.call_args_list},{3,4,7})
        self.assertEqual({call.args[0].user_id for call in alerts.finish.call_args_list},{5,6})
        for member in members.values():member.send.assert_not_awaited()
        guild.get_channel.assert_called_once_with(2)

        # A failed channel POST is not retried as a second tag. A preflight failure can be retried.
        alerts.finish.reset_mock()
        channel.send.side_effect = discord.HTTPException(SimpleNamespace(status=503,reason='Unavailable'),'Retry')
        batch[:] = batch[:1]
        await deliver()
        alerts.finish.assert_not_called()
        guild.fetch_member.side_effect = channel.send.side_effect
        await deliver()
        alerts.finish.assert_called_once_with(batch[0],retry=True)
