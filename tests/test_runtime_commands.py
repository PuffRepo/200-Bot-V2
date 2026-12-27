"""Build real Pycord commands but interrupt startup before any login/API call."""
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
ROOT=Path(__file__).resolve().parents[1]
class StopBeforeLogin(Exception):pass

@unittest.skipUnless(importlib.util.find_spec('discord'),'Install requirements-v2-lab.txt to check real Pycord command construction')
class RuntimeCommandsTest(unittest.IsolatedAsyncioTestCase):
    async def construct(self,mode,exercise=None):
        import discord
        with patch.object(sys,'path',[str(ROOT/'scripts'),*sys.path]):
            from scripts.v2_lab import serve_lab
        bots=[];original=discord.Bot.__init__
        def capture(bot,*args,**kwargs):original(bot,*args,**kwargs);bots.append(bot)
        async def no_login(*args,**kwargs):raise StopBeforeLogin()
        with tempfile.TemporaryDirectory() as directory:
            runtime=None
            if mode=='production':
                from v2.runtime_config import load_runtime
                config=json.loads((ROOT/'settings/production.example.json').read_text())
                config.update(enabled=True,application_id='999',database_path=str(Path(directory)/'production.sqlite3'))
                config['roles'].update(reporter='2',placement='3',loungeless='4',chat_restricted='5',staff=['6'])
                config['roles']['ranks']={k:str(i) for i,k in enumerate(config['roles']['ranks'],10)}
                config['channels']={k:str(i) for i,k in enumerate(config['channels'],100)}
                config['tiers']={'tier-all':{'submission_channel_id':'200','results_channel_id':'201'},'tier-c':{'submission_channel_id':'202','results_channel_id':'203'},'tier-b':{'submission_channel_id':'204','results_channel_id':'205'},'tier-a':{'submission_channel_id':'206','results_channel_id':'207'}}
                path=Path(directory)/'config.json';path.write_text(json.dumps(config));runtime=load_runtime(path)
            with patch.dict(os.environ,{'V2_LAB_DB':str(Path(directory)/'lab.sqlite3'),'V2_LAB_MEMBER_CONFIG':''}),patch.object(discord.Bot,'__init__',capture),patch.object(discord.Bot,'start',no_login):
                with self.assertRaises(StopBeforeLogin):await serve_lab('NOT-A-REAL-TOKEN',runtime)
            self.built_bot=bots[0]
            if exercise:await exercise(bots[0],runtime)
            return {c.name for c in bots[0].pending_application_commands}

    async def test_mogi_commands_are_opt_in_and_keep_the_table_command(self):
        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'0','LOUNGE_MOGI_TEAM_DRAW':'invalid'}):
            disabled=await self.construct('production')
        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'1','LOUNGE_MOGI_QUEUE_TIERS':'tier-all',
                                    'LOUNGE_RESTRICTED_CHAT_PHRASES':'nice'}):
            enabled=await self.construct('production')
        self.assertNotIn('mogi',disabled|enabled)
        self.assertIn('table',disabled&enabled)
        self.assertEqual(enabled-disabled,{'start','can','c','canhost','ch','drop','d','dropall','da',
            'list','l','queues','ml','lineups','mllu','vote','votes','teams','end','nextqueue','esn','p',
            'recruit','room','finish','notify','remove','r','checkin','say','s','notifyme','unnotifyme','listnotifyme'})
        self.assertTrue(self.built_bot.intents.guild_messages)
        self.assertFalse(self.built_bot.intents.message_content)

    async def test_mogi_team_draw_environment_is_normalized_and_passed_to_queue(self):
        from v2.mogi_queue import MogiQueues

        for setting, expected in ((None,'balanced'),('  ','balanced'),(' BaLaNcEd ','balanced'),(' RANDOM ','random')):
            with self.subTest(setting=setting), patch.dict(os.environ,{
                'LOUNGE_MOGI_QUEUE_ENABLED':'1','LOUNGE_MOGI_QUEUE_TIERS':'tier-all',
                'LOUNGE_MOGI_TEAM_DRAW':setting or '',
            }), patch('v2.mogi_queue.MogiQueues',wraps=MogiQueues) as create:
                if setting is None:
                    del os.environ['LOUNGE_MOGI_TEAM_DRAW']
                await self.construct('production')
                create.assert_called_once()
                self.assertEqual(create.call_args.kwargs['team_draw'],expected)

    async def test_invalid_mogi_team_draw_stops_before_opening_the_database(self):
        from v2.lab_store import LabError
        with patch.object(sys,'path',[str(ROOT/'scripts'),*sys.path]):
            from scripts.v2_lab import serve_lab

        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'1','LOUNGE_MOGI_TEAM_DRAW':'shuffle'}), \
                patch('scripts.v2_lab.LabStore') as create_store, patch('discord.Bot') as create_bot:
            with self.assertRaisesRegex(LabError,r'LOUNGE_MOGI_TEAM_DRAW must be balanced or random'):
                await serve_lab('NOT-A-REAL-TOKEN')
            create_store.assert_not_called()
            create_bot.assert_not_called()

    async def test_guild_chat_keeps_waiting_seats_without_message_content(self):
        from datetime import datetime,timezone
        import discord

        async def exercise(bot,runtime):
            self.assertTrue(bot.intents.guild_messages)
            self.assertFalse(bot.intents.message_content)
            callback=bot.on_message
            seen=dict(zip(callback.__code__.co_freevars,(c.cell_contents for c in callback.__closure__)))
            queues=seen['queues']
            guild=SimpleNamespace(id=runtime['guild_id'])
            author=SimpleNamespace(id=123,bot=False,roles=[])
            class Chat:
                channel=SimpleNamespace(id=200)
                webhook_id=None
                type=discord.MessageType.default
                created_at=datetime.fromtimestamp(1700000020,timezone.utc)
                @property
                def content(self):
                    raise AssertionError('The bot must not read message content')
            msg=Chat()
            msg.guild=guild
            msg.author=author
            msg.delete=AsyncMock()
            with patch.object(queues,'record_chat') as activity:
                await callback(msg)
                activity.assert_called_once_with(200,123,posted_at=1700000020)
                activity.reset_mock()
                msg.channel=SimpleNamespace(id=202)
                await callback(msg)
                msg.channel=SimpleNamespace(id=200)
                msg.guild=SimpleNamespace(id=99)
                await callback(msg)
                msg.guild=guild
                author.bot=True
                await callback(msg)
                author.bot=False
                msg.webhook_id=456
                await callback(msg)
                msg.webhook_id=None
                author.roles=[SimpleNamespace(id=runtime['roles']['loungeless'])]
                await callback(msg)
                author.roles=[]
                msg.type=discord.MessageType.pins_add
                await callback(msg)
                activity.assert_not_called()
                msg.type=discord.MessageType.reply
                author.roles=[SimpleNamespace(id=runtime['roles']['chat_restricted'])]
                await callback(msg)
                msg.delete.assert_awaited_once_with()
                activity.assert_not_called()

        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'1','LOUNGE_MOGI_QUEUE_TIERS':'tier-all'}):
            await self.construct('production',exercise)

    async def test_restricted_chat_enforcement_does_not_depend_on_mogi_queues(self):
        import discord

        async def exercise(bot,runtime):
            self.assertTrue(bot.intents.guild_messages)
            self.assertFalse(bot.intents.message_content)
            message=SimpleNamespace(guild=SimpleNamespace(id=runtime['guild_id']),channel=SimpleNamespace(id=800),
                type=discord.MessageType.default,webhook_id=None,delete=AsyncMock(),
                author=SimpleNamespace(bot=False,roles=[SimpleNamespace(id=runtime['roles']['chat_restricted'])]))
            await bot.on_message(message)
            message.delete.assert_awaited_once_with()

        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'0'}):
            await self.construct('production',exercise)

    async def test_mogi_aliases_preserve_access_and_dispatch_to_the_shared_roster(self):
        async def exercise(bot,runtime):
            commands={c.name:c for c in bot.pending_application_commands}
            for alias, handler in [('c','can'),('ch','canhost'),('d','drop'),('l','list'),
                                   ('ml','queues'),('mllu','lineups'),('da','dropall'),
                                   ('esn','nextqueue'),('p','recruit'),('r','remove')]:
                self.assertIs(commands[alias].callback,commands[handler].callback)
            actor=SimpleNamespace(id=101,roles=[SimpleNamespace(id=runtime['roles']['chat_restricted'])],
                                  guild_permissions=SimpleNamespace(manage_guild=False))
            guild=SimpleNamespace(get_channel=lambda cid:SimpleNamespace(
                permissions_for=lambda _:SimpleNamespace(view_channel=cid==200)))
            ctx=SimpleNamespace(author=actor,guild=guild,guild_id=runtime['guild_id'],channel_id=200,
                respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            callback=commands['can'].callback
            join=dict(zip(callback.__code__.co_freevars,(x.cell_contents for x in callback.__closure__)))['join']
            queues=dict(zip(join.__code__.co_freevars,(x.cell_contents for x in join.__closure__)))['queues']
            with queues.store.connect() as db:
                db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                               [(i,'Player '+str(i)) for i in range(101,114)])
            started_at=queues.clock()
            queues.clock=lambda:started_at
            queues.start(202,101)
            queues.join(202,101)
            queues.start(200,102)
            for uid in range(102,114):
                queues.join(200,uid)
            queues.vote(200,102,3)
            await commands['mllu'].callback(ctx)
            msg=ctx.followup.send.call_args.args[0]
            self.assertIn('Player 102',msg)
            self.assertNotIn('<#202>',msg)
            self.assertNotIn('Player 101',msg)
            self.assertTrue(ctx.followup.send.call_args.kwargs['ephemeral'])
            await commands['votes'].callback(ctx)
            self.assertIn('3v3: 1',ctx.followup.send.call_args.args[0])
            queues.clock=lambda:started_at+15
            await commands['da'].callback(ctx)
            self.assertEqual(queues.lineup(202)['players'],[])
            self.assertEqual(len(queues.lineup(200)['players']),12)
            actor.id=102
            actor.roles=[SimpleNamespace(id=runtime['roles']['loungeless'])]
            await commands['d'].callback(ctx)
            self.assertIn('restricted',ctx.respond.call_args.args[0])
            self.assertEqual(len(queues.lineup(200)['players']),12)
        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'1','LOUNGE_MOGI_QUEUE_TIERS':'tier-all,tier-c'}):
            await self.construct('production',exercise)

    async def test_chat_restricted_player_can_join_and_vote_without_staff_access(self):
        from datetime import datetime, timezone
        import discord
        from v2.mogi_discord import VoteButtons

        async def exercise(bot,runtime):
            commands={c.name:c.callback for c in bot.pending_application_commands}
            callback=bot.on_message
            wiring=dict(zip(callback.__code__.co_freevars,(c.cell_contents for c in callback.__closure__)))
            queues=wiring['queues']
            with queues.store.connect() as db:
                db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                               [(uid,f'Player {uid}') for uid in range(101,113)])
            guild_id=runtime['guild_id']
            restricted_role=SimpleNamespace(id=runtime['roles']['chat_restricted'])
            loungeless_role=SimpleNamespace(id=runtime['roles']['loungeless'])
            actor=SimpleNamespace(id=777,roles=[restricted_role],guild_permissions=SimpleNamespace(manage_guild=False))
            channel=SimpleNamespace(send=AsyncMock())
            interaction=SimpleNamespace(user=actor,guild_id=guild_id,channel_id=200,id=1000,
                created_at=datetime.now(timezone.utc),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
                followup=SimpleNamespace(send=AsyncMock()),delete_original_response=AsyncMock())
            ctx=SimpleNamespace(author=actor,guild_id=guild_id,channel_id=200,channel=channel,
                respond=AsyncMock(),defer=AsyncMock(),followup=interaction.followup,interaction=interaction)
            await commands['c'](ctx)
            self.assertIn('Verify with the Lounge bot',ctx.followup.send.call_args.args[0])
            channel.send.assert_not_awaited()

            actor.id=101
            await commands['c'](ctx)
            self.assertEqual([p['user_id'] for p in queues.lineup(200)['players']],[101])
            panel=channel.send.call_args.kwargs['view']
            self.addCleanup(panel.stop)
            can=next(button for button in panel.children if button.label=='Can')
            actor.id=102
            with patch.object(discord,'ApplicationContext',return_value=ctx):
                actor.roles=[restricted_role,loungeless_role]
                await can.callback(interaction)
                self.assertEqual([p['user_id'] for p in queues.lineup(200)['players']],[101])
                actor.roles=[restricted_role]
                await can.callback(interaction)
            self.assertEqual([p['user_id'] for p in queues.lineup(200)['players']],[101,102])
            await commands['notify'](ctx)
            self.assertIn('Reporter or staff permission',ctx.respond.call_args.args[0])

            for uid in range(103,113):queues.join(200,uid)
            voting=VoteButtons(queues,guild_id,queues.lineup(200),wiring['is_loungeless'])
            self.addCleanup(voting.stop)
            await voting.children[0].callback(interaction)
            self.assertIn('Vote recorded: FFA',ctx.followup.send.call_args.args[0])
            self.assertTrue(ctx.followup.send.call_args.kwargs['ephemeral'])
            actor.roles=[restricted_role,loungeless_role]
            interaction.id+=1
            await voting.children[1].callback(interaction)
            tally=queues.lineup(200)['vote_counts']
            self.assertEqual((tally[1],tally[2]),(1,0))

        with patch.dict(os.environ,{'LOUNGE_MOGI_QUEUE_ENABLED':'1','LOUNGE_MOGI_QUEUE_TIERS':'tier-all'}):
            await self.construct('production',exercise)

    async def test_chat_restricted_reporter_can_open_and_use_table_confirmation_in_tier_channel(self):
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='table')
            callback=command.callback
            wiring=dict(zip(callback.__code__.co_freevars,(c.cell_contents for c in callback.__closure__)))
            publisher,store=wiring['publisher'],wiring['store']
            with store.connect() as db:
                db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                               [(uid,f'Player {uid}') for uid in range(101,113)])
            scores='\n'.join(f'Player {uid} 82' for uid in range(101,113))
            restricted_role=SimpleNamespace(id=runtime['roles']['chat_restricted'])
            reporter_role=SimpleNamespace(id=runtime['roles']['reporter'])
            actor=SimpleNamespace(id=101,roles=[restricted_role],guild_permissions=SimpleNamespace(manage_guild=False))
            tier=runtime['tiers']['tier-all']
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=tier['submission_channel_id'],
                respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            with patch.object(publisher,'destination',new_callable=AsyncMock), \
                    patch.object(publisher,'prepare',new_callable=AsyncMock), \
                    patch('scripts.v2_lab.render_results',return_value=b'fake for permission test'):
                await callback(ctx,2,scores)
                self.assertIn('Reporter/staff permission',ctx.respond.call_args.args[0])
                ctx.defer.assert_not_called()
                actor.roles=[restricted_role,reporter_role]
                evidence='https://example.com/table-evidence'
                await callback(ctx,2,scores,evidence=evidence)
                self.assertNotIn(evidence,ctx.followup.send.call_args.args[0])
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT evidence FROM tables').fetchone()[0],evidence)
                options=ctx.followup.send.call_args.kwargs
                view=options['view']
                self.addCleanup(view.stop)
                self.addCleanup(options['files'][0].close)
                interaction=SimpleNamespace(user=actor,guild_id=ctx.guild_id,channel_id=ctx.channel_id,
                    response=SimpleNamespace(send_message=AsyncMock()))
                self.assertTrue(await view.interaction_check(interaction))
                interaction.channel_id=tier['results_channel_id']
                self.assertFalse(await view.interaction_check(interaction))
                interaction.channel_id=ctx.channel_id
                actor.roles.append(SimpleNamespace(id=runtime['roles']['loungeless']))
                self.assertFalse(await view.interaction_check(interaction))

        await self.construct('production',exercise)

    async def test_swapscore_routes_and_confirms_for_the_original_reporter_only(self):
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='swapscore')
            seen=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            swaps,publisher=seen['score_swaps'],seen['publisher']
            actor=SimpleNamespace(id=101,roles=[SimpleNamespace(id=runtime['roles']['reporter'])],
                                  guild_permissions=SimpleNamespace(manage_guild=False))
            tier=runtime['tiers']['tier-all']
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=tier['submission_channel_id'],
                respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            preview={'tier':'tier-all','digest':'exact','changes':[dict(name='A',before=90,after=70),dict(name='B',before=70,after=90)]}
            with patch.object(swaps,'preview',return_value=preview),patch.object(swaps,'apply') as apply, \
                 patch.object(publisher,'destination',new=AsyncMock()),patch.object(publisher,'publish',new=AsyncMock()) as publish:
                ctx.channel_id=runtime['tiers']['tier-c']['results_channel_id']
                await command.callback(ctx,'A','B',42,'Names reversed')
                self.assertIn('configured tier',ctx.followup.send.call_args.args[0])
                ctx.channel_id=tier['results_channel_id']
                await command.callback(ctx,'A','B',42,'Names reversed')
                view=ctx.followup.send.call_args.kwargs['view']
                self.assertIn('90 → 70',ctx.followup.send.call_args.args[0])
                interaction=SimpleNamespace(guild_id=ctx.guild_id,channel_id=ctx.channel_id,
                    user=SimpleNamespace(id=202,roles=actor.roles,guild_permissions=actor.guild_permissions),
                    response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
                    followup=SimpleNamespace(send=AsyncMock()),edit_original_response=AsyncMock())
                self.assertFalse(await view.interaction_check(interaction))
                interaction.user=actor
                actor.roles=[]
                self.assertFalse(await view.interaction_check(interaction))
                actor.roles=[SimpleNamespace(id=runtime['roles']['reporter'])]
                self.assertTrue(await view.interaction_check(interaction))
                apply.assert_not_called()
                await view.children[0].callback(interaction)
                await view.children[0].callback(interaction)
                apply.assert_called_once_with(42,101,'A','B','Names reversed','exact',allow_other=False,tier='tier-all')
                publish.assert_awaited_once_with(42)
                self.assertIn('MMR unchanged',interaction.edit_original_response.call_args.kwargs['content'])
        await self.construct('production',exercise)

    async def test_registered_member_flag_request_and_staff_queue_approval(self):
        from v2.countries import player_countries
        async def exercise(bot,runtime):
            commands={c.name:c for c in bot.pending_application_commands}
            command=commands['flag']
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            flags=closure['flag_requests'];store=flags.store
            actor=SimpleNamespace(id=123,roles=[],guild_permissions=SimpleNamespace(manage_guild=False))
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            with patch.object(bot,'fetch_channel',new=AsyncMock(return_value=SimpleNamespace(send=AsyncMock()))):
                await command.callback(ctx,'Japan','Member context')
                self.assertIn('name/flag-request channel',ctx.respond.call_args.args[0])
                ctx.channel_id=runtime['channels']['name_requests']
                await command.callback(ctx,'Japan','Member context')
                self.assertIn('registered and verified',ctx.followup.send.call_args.args[0])
                with store.connect() as db:db.execute("INSERT INTO players(user_id,name,verified_by) VALUES (123,'Member',999)")
                actor.roles=[SimpleNamespace(id=runtime['roles']['loungeless'])]
                await command.callback(ctx,'Japan','Member context')
                self.assertIn('Loungeless',ctx.respond.call_args.args[0])
                actor.roles=[SimpleNamespace(id=runtime['roles']['chat_restricted'])]
                await command.callback(ctx,'Japan','Member context')
                self.assertIn('recorded for staff review',ctx.followup.send.call_args.args[0])
                with store.connect() as db:
                    self.assertEqual(player_countries(db),{})
                    flag_id=db.execute('SELECT id FROM flag_requests').fetchone()[0]
                verify_id=store.request_verify(456,'https://mkcentral.com/registry/players/profile?id=456')
                actor.id=999;actor.guild_permissions.manage_guild=True;ctx.channel_id=runtime['channels']['debug']
                await commands['pending'].callback(ctx)
                queue=ctx.followup.send.call_args.kwargs['view']
                self.assertEqual({o.value for o in queue.select.options},{str(verify_id),f'flag:{flag_id}'})
                interaction=SimpleNamespace(user=actor,guild_id=runtime['guild_id'],response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()),edit_original_response=AsyncMock())
                await queue.choose(interaction,f'flag:{flag_id}')
                view=interaction.followup.send.call_args.kwargs['view']
                self.assertIn('Japan (JP)',interaction.followup.send.call_args.args[0])
                actor.guild_permissions.manage_guild=False
                self.assertFalse(await view.interaction_check(interaction))
                actor.guild_permissions.manage_guild=True
                self.assertTrue(await view.interaction_check(interaction))
                await view.children[0].callback(interaction)
                await view.children[0].callback(interaction)
                with store.connect() as db:
                    self.assertEqual(player_countries(db),{123:'JP'})
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM player_country_audit').fetchone()[0],1)
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM member_sync_jobs').fetchone()[0],0)
                    self.assertEqual(db.execute('SELECT status FROM requests WHERE id=?',(verify_id,)).fetchone()[0],'pending')
                queue.stop();view.stop()
                # A later staff correction invalidates an already-open flag preview.
                from v2.countries import set_country
                next_id=flags.request(123,'US')
                await queue.choose(interaction,f'flag:{next_id}')
                stale_view=interaction.followup.send.call_args.kwargs['view']
                set_country(store,123,'CA',100,'Concurrent staff correction')
                await stale_view.children[0].callback(interaction)
                self.assertFalse(stale_view.finished)
                self.assertTrue(stale_view.children[0].disabled)
                await stale_view.children[1].callback(interaction)
                with store.connect() as db:
                    self.assertEqual(player_countries(db),{123:'CA'})
                    self.assertEqual(db.execute('SELECT status FROM flag_requests WHERE id=?',(next_id,)).fetchone()[0],'rejected')
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM player_country_audit').fetchone()[0],2)
        await self.construct('production',exercise)

    async def test_empty_command_lists_omit_view_for_ephemeral_followups(self):
        async def exercise(bot,runtime):
            async def strict_send(*args,**kwargs):
                # Pycord treats an explicitly supplied view differently from omission.
                if 'view' in kwargs and kwargs['view'] is None:
                    raise AttributeError("'NoneType' object has no attribute 'timeout'")
            ctx=SimpleNamespace(author=SimpleNamespace(id=999,roles=[],guild_permissions=SimpleNamespace(manage_guild=True)),
                guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],respond=AsyncMock(),
                defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock(side_effect=strict_send)))
            commands={c.name:c for c in bot.pending_application_commands}
            for name,args,expected in [('pending',(),'No pending requests.'),
                                       ('unstrike',(SimpleNamespace(id=123),'Reviewed request'),'no active season strikes'),
                                       ('corrections',(),'No outstanding correction')]:
                await commands[name].callback(ctx,*args)
                call=ctx.followup.send.call_args
                self.assertIn(expected,call.args[0]);self.assertTrue(call.kwargs['ephemeral'])
                self.assertNotIn('view',call.kwargs)
            ctx.respond.assert_not_awaited()
        await self.construct('production',exercise)

    async def test_pending_requests_still_offer_the_authorized_choice_view(self):
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='pending')
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            request=closure['store'].request_verify(123,'https://mkcentral.com/registry/players/profile?id=123')
            ctx=SimpleNamespace(author=SimpleNamespace(id=999,roles=[],guild_permissions=SimpleNamespace(manage_guild=True)),
                guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],respond=AsyncMock(),
                defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            await command.callback(ctx)
            view=ctx.followup.send.call_args.kwargs['view']
            self.assertEqual(view.actor_id,999);self.assertEqual(view.select.options[0].value,str(request))
            self.assertTrue(ctx.followup.send.call_args.kwargs['ephemeral'])
            view.stop()
        await self.construct('production',exercise)

    async def test_reduce_loss_reporter_confirmation_cancel_and_retry(self):
        from v2.lab_ratings import LabRatings
        from v2.member_sync import MemberSync
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='reduce_loss')
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            store=closure['reductions'].store
            ratings=LabRatings(store)
            with store.connect() as db:
                for uid in range(1,13):
                    db.execute('INSERT INTO players(user_id,mkc_id,name,verified_by) VALUES (?,?,?,999)',(uid,uid,f'P{uid}'))
                    db.execute("INSERT INTO season_ratings(season,user_id,mmr) VALUES ('S9',?,6000)",(uid,))
            table=store.submit_table(999,2,' '.join(f'P{i} {s}' for i,s in enumerate([100,100,90,90,85,85,80,80,70,70,67,67],1)))
            ratings.apply(table,999,ratings.preview(table,True)['digest'],True)
            actor=SimpleNamespace(id=999,roles=[],guild_permissions=SimpleNamespace(manage_guild=False))
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],
                respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            member=SimpleNamespace(id=12)
            await command.callback(ctx,member,table,'1/2','Disconnected')
            ctx.respond.assert_awaited_once();ctx.defer.assert_not_awaited()
            actor.roles=[SimpleNamespace(id=runtime['roles']['reporter'])]
            await command.callback(ctx,member,table,'1/2','Disconnected')
            view=ctx.followup.send.call_args.kwargs['view']
            interaction=SimpleNamespace(user=actor,guild_id=runtime['guild_id'],response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()),edit_original_response=AsyncMock())
            actor.roles=[]
            self.assertFalse(await view.interaction_check(interaction))
            actor.roles=[SimpleNamespace(id=runtime['roles']['reporter'])]
            interaction.user=SimpleNamespace(id=998)
            self.assertFalse(await view.interaction_check(interaction))
            interaction.user=actor
            self.assertTrue(await view.interaction_check(interaction))
            await view.children[1].callback(interaction)  # Cancel
            self.assertEqual(ratings.player_statistics(12)['refunds'],0)
            await command.callback(ctx,member,table,'1/2','Disconnected')
            view=ctx.followup.send.call_args.kwargs['view']
            # Simulate an API role failure: durable work remains; credit cannot repeat.
            with patch.object(MemberSync,'drain',new=AsyncMock(return_value=[12])), patch.object(bot,'fetch_channel',new=AsyncMock(return_value=SimpleNamespace(send=AsyncMock()))):
                await view.children[0].callback(interaction)
                await view.children[0].callback(interaction)
            self.assertTrue(view.finished)
            self.assertEqual(ratings.player_statistics(12)['refunds'],100)
            with store.connect() as db:self.assertEqual(db.execute('SELECT pending FROM member_sync_jobs WHERE user_id=12').fetchone()[0],1)
            self.assertIn('synchronization pending',interaction.edit_original_response.call_args.kwargs['content'])
            # A transport/queue exception after commit must not report a failed refund.
            await command.callback(ctx,SimpleNamespace(id=11),table,'1/2','Disconnected too')
            view=ctx.followup.send.call_args.kwargs['view']
            with patch.object(MemberSync,'queue',side_effect=RuntimeError('transport failure')), patch.object(bot,'fetch_channel',new=AsyncMock(return_value=SimpleNamespace(send=AsyncMock()))):
                await view.children[0].callback(interaction)
            self.assertTrue(view.finished)
            self.assertEqual(ratings.player_statistics(11)['refunds'],100)
            self.assertIn('recorded once',interaction.edit_original_response.call_args.kwargs['content'])
            self.assertIn('already recorded',interaction.edit_original_response.call_args.kwargs['content'])
        await self.construct('production',exercise)

    async def test_sync_feedback_excludes_unrelated_jobs_and_detects_new_pending_work(self):
        from v2.member_sync import MemberSync
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='reduce_loss')
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            store=closure['reductions'].store
            sync=closure['sync_members']
            with store.connect() as db:
                db.execute('INSERT INTO member_sync_jobs(user_id) VALUES (101),(102)')
            async def unrelated_failure():
                with store.connect() as db:db.execute('UPDATE member_sync_jobs SET pending=0 WHERE user_id=101')
                return [102]
            with patch.object(MemberSync,'drain',side_effect=unrelated_failure):
                self.assertEqual(await sync([101]),'Discord member roles/names synchronized.')
                fix=next(c for c in bot.pending_application_commands if c.name=='fix_roles')
                ctx=SimpleNamespace(author=SimpleNamespace(id=999,roles=[],guild_permissions=SimpleNamespace(manage_guild=True)),
                    guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],respond=AsyncMock(),
                    defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
                await fix.callback(ctx,SimpleNamespace(id=101))
                self.assertEqual(ctx.followup.send.call_args.args[0],'Discord member roles/names synchronized.')
            # A newer generation may remain pending even when this drain reported no errors.
            with patch.object(MemberSync,'drain',new=AsyncMock(return_value=[])):
                self.assertIn('1 requested member(s)',await sync([101]))
        await self.construct('production',exercise)

    async def test_country_requires_staff_and_records_source(self):
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='set_country')
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            store=closure['store']
            with store.connect() as db:db.execute("INSERT INTO players(user_id,name,verified_by) VALUES (123,'Player',999)")
            actor=SimpleNamespace(id=999,roles=[SimpleNamespace(id=runtime['roles']['reporter'])],guild_permissions=SimpleNamespace(manage_guild=False))
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            await command.callback(ctx,SimpleNamespace(id=123),'JP','Verified MKC profile')
            ctx.respond.assert_awaited_once();ctx.defer.assert_not_awaited()
            actor.roles=[SimpleNamespace(id=runtime['roles']['staff'][0])]
            await command.callback(ctx,SimpleNamespace(id=123),'JP','Verified MKC profile')
            with store.connect() as db:
                self.assertEqual(tuple(db.execute('SELECT country_code,actor_id,reason FROM player_countries').fetchone()),('JP',999,'Verified MKC profile'))
            await command.callback(ctx,SimpleNamespace(id=123),'ZZ','Invalid input')
            self.assertIn('ISO two-letter',ctx.followup.send.call_args.args[0])
        await self.construct('production',exercise)

    async def test_stats_attaches_mmr_graph_and_empty_filter_has_no_graph(self):
        from v2.lab_ratings import LabRatings
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='stats')
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            store=closure['store'];ratings=LabRatings(store)
            with store.connect() as db:
                for uid in range(1,13):
                    db.execute('INSERT INTO players(user_id,mkc_id,name,verified_by) VALUES (?,?,?,999)',(uid,uid,f'P{uid}'))
                    db.execute("INSERT INTO season_ratings(season,user_id,mmr) VALUES ('S9',?,6000)",(uid,))
            raw=' '.join(f'P{i} {score}' for i,score in enumerate([100,100,90,90,85,85,80,80,70,70,67,67],1))
            table=store.submit_table(999,2,raw)
            ratings.apply(table,999,ratings.preview(table,True)['digest'],True)
            actor=SimpleNamespace(id=12,roles=[],guild_permissions=SimpleNamespace(manage_guild=False))
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            await command.callback(ctx)
            message=ctx.followup.send.call_args.kwargs
            self.assertEqual(message['embed'].image.url,'attachment://stats.png')
            self.assertEqual(message['file'].filename,'stats.png')
            self.assertTrue(message['file'].fp.read().startswith(b'\x89PNG'))
            message['file'].close()
            await command.callback(ctx,tier='c')
            self.assertNotIn('file',ctx.followup.send.call_args.kwargs)
            self.assertIn('No matching tables',[f.name for f in ctx.followup.send.call_args.kwargs['embed'].fields])
        await self.construct('production',exercise)

    async def test_stats_default_self_filters_empty_and_access(self):
        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='stats')
            closure=dict(zip(command.callback.__code__.co_freevars,(c.cell_contents for c in command.callback.__closure__)))
            store=closure['store']
            with store.connect() as db:
                db.execute("INSERT INTO players(user_id,mkc_id,name,verified_by) VALUES (123,123,'国際 ★',999)")
            actor=SimpleNamespace(id=123,roles=[],guild_permissions=SimpleNamespace(manage_guild=False))
            ctx=SimpleNamespace(author=actor,guild_id=runtime['guild_id'],channel_id=runtime['channels']['debug'],
                respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            await command.callback(ctx)
            embed=ctx.followup.send.call_args.kwargs['embed']
            self.assertEqual(embed.title,'S9 Player Statistics')
            self.assertIn('No matching tables',[field.name for field in embed.fields])
            self.assertIn('Unplaced',embed.fields[0].value)
            await command.callback(ctx,player='国際 ★',tier='c',last=10)
            self.assertIn('tier-c',ctx.followup.send.call_args.kwargs['embed'].footer.text)
            await command.callback(ctx,last=0)
            self.assertIn('between 1 and 1000',ctx.followup.send.call_args.args[0])
            await command.callback(ctx,member=SimpleNamespace(id=123),player='国際 ★')
            self.assertIn('not both',ctx.followup.send.call_args.args[0])
            actor.roles=[SimpleNamespace(id=runtime['roles']['chat_restricted'])]
            await command.callback(ctx)
            self.assertEqual(ctx.followup.send.call_args.kwargs['embed'].title,'S9 Player Statistics')
            actor.roles=[SimpleNamespace(id=runtime['roles']['loungeless'])]
            await command.callback(ctx)
            ctx.respond.assert_awaited_once()
        await self.construct('production',exercise)
    async def test_lab_commands_construct_without_connection(self):
        commands=await self.construct('lab')
        self.assertTrue({'v2table','v2swapscore','v2verify','v2unstrike','v2mmrdeduct','v2fixroles','v2change_discord_account'}<=commands)
    async def test_production_command_names_construct_without_connection(self):
        commands=await self.construct('production')
        self.assertTrue({'table','swapscore','verify','unstrike','mmr_penalty','reduce_loss','stats','flag','set_country','fix_roles','strikes','mmr','change_discord_account'}<=commands)
        self.assertFalse(any(name.startswith('v2') for name in commands))

    async def test_account_transfer_is_private_staff_only_and_rechecks_live_members(self):
        import discord
        from v2.countries import set_country

        async def exercise(bot,runtime):
            command=next(c for c in bot.pending_application_commands if c.name=='change_discord_account')
            options={option.name:option for option in command.options}
            self.assertEqual(options['old_discord_id'].input_type,discord.SlashCommandOptionType.string)
            self.assertEqual(options['new_account'].input_type,discord.SlashCommandOptionType.user)
            self.assertTrue(options['reason'].required)
            self.assertEqual(options['replace_unused_profile'].input_type,discord.SlashCommandOptionType.boolean)
            self.assertFalse(options['replace_unused_profile'].required)
            self.assertEqual(options['review_flag_history'].input_type,discord.SlashCommandOptionType.boolean)
            self.assertFalse(options['review_flag_history'].required)
            callback=command.callback
            closure=dict(zip(callback.__code__.co_freevars,(c.cell_contents for c in callback.__closure__)))
            store,members,transfers=(closure[key] for key in ('store','members','account_transfers'))
            with store.connect() as db:
                db.execute("INSERT INTO players(user_id,name,verified_by) VALUES(101,'Lounge Racer',999)")

            guild_id=runtime['guild_id']
            debug=runtime['channels']['debug']
            staff_role=SimpleNamespace(id=runtime['roles']['staff'][0])
            restriction_roles=[SimpleNamespace(id=runtime['roles'][key]) for key in ('loungeless','chat_restricted')]
            actor=SimpleNamespace(id=999,roles=[staff_role],guild_permissions=SimpleNamespace(manage_guild=False))
            guild=SimpleNamespace(id=guild_id,owner_id=400,me=SimpleNamespace(top_role=99))
            old_member=SimpleNamespace(id=101,guild=guild,bot=False,top_role=1,roles=restriction_roles)
            new_member=SimpleNamespace(id=202,guild=guild,bot=False,top_role=1,roles=[])
            old_error=None

            async def fetch_member(uid):
                if uid==old_member.id:
                    if old_error is not None:raise old_error
                    return old_member
                self.assertEqual(uid,new_member.id)
                return new_member

            guild.fetch_member=AsyncMock(side_effect=fetch_member)
            ctx=SimpleNamespace(author=actor,guild_id=guild_id,channel_id=debug,
                respond=AsyncMock(),defer=AsyncMock(),followup=SimpleNamespace(send=AsyncMock()))
            interaction=SimpleNamespace(user=actor,guild_id=guild_id,channel_id=debug,
                response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
                followup=SimpleNamespace(send=AsyncMock()),edit_original_response=AsyncMock())
            explanation='Confirmed identity in staff ticket'

            async def open_preview():
                await callback(ctx,'101',new_member,explanation)

            apply_transfer=transfers.apply
            def apply_while_member_sync_paused(*args,**kwargs):
                self.assertTrue(members.lock.locked())
                return apply_transfer(*args,**kwargs)
            async def drain_after_release():
                self.assertFalse(members.lock.locked())

            with patch.object(bot,'get_guild',return_value=guild),patch.object(members,'preflight',new_callable=AsyncMock), \
                    patch.object(members,'drain',new_callable=AsyncMock,side_effect=drain_after_release) as drain, \
                    patch.object(transfers,'apply',side_effect=apply_while_member_sync_paused) as apply:
                ctx.channel_id=runtime['channels']['support']
                await open_preview()
                self.assertTrue(ctx.respond.call_args.kwargs['ephemeral'])
                ctx.channel_id=debug
                actor.roles=[SimpleNamespace(id=runtime['roles']['reporter'])]
                await open_preview()
                self.assertIn('Staff only',ctx.respond.call_args.args[0])
                guild.fetch_member.assert_not_awaited()
                actor.roles=[staff_role]

                await open_preview()
                self.assertIn('Loungeless, Chat Restricted',ctx.followup.send.call_args.args[0])
                new_member.roles=restriction_roles
                old_member.top_role=guild.me.top_role
                await open_preview()
                self.assertIn('cannot manage the old account',ctx.followup.send.call_args.args[0])
                old_member.top_role=1
                with store.connect() as db:
                    db.execute("INSERT INTO member_restrictions(user_id,season,offenses) VALUES(101,'S9',1)")
                await open_preview()
                self.assertIn('stored restriction is inactive',ctx.followup.send.call_args.args[0])
                with store.connect() as db:
                    db.execute('DELETE FROM member_restrictions WHERE user_id=101')
                await open_preview()
                self.assertTrue(ctx.followup.send.call_args.kwargs['ephemeral'])
                self.assertIn('both accounts belong to the same person',ctx.followup.send.call_args.args[0])
                view=ctx.followup.send.call_args.kwargs['view']
                self.addCleanup(view.stop)
                self.assertEqual([child.label for child in view.children],['Confirm same player','Cancel'])

                interaction.user=SimpleNamespace(id=998,roles=[staff_role],guild_permissions=actor.guild_permissions)
                self.assertFalse(await view.interaction_check(interaction))
                self.assertTrue(interaction.response.send_message.call_args.kwargs['ephemeral'])
                interaction.user=actor
                actor.roles=[]
                self.assertFalse(await view.interaction_check(interaction))
                actor.roles=[staff_role]
                self.assertTrue(await view.interaction_check(interaction))
                new_member.roles=restriction_roles[:1]
                await view.children[0].callback(interaction)
                self.assertIn('Chat Restricted',interaction.followup.send.call_args.args[0])
                apply.assert_not_called()
                await view.children[1].callback(interaction)
                self.assertIn('canceled',interaction.edit_original_response.call_args.kwargs['content'])
                apply.assert_not_called()

                new_member.roles=restriction_roles
                old_error=discord.NotFound(SimpleNamespace(status=404,reason='Not Found'),{'code':10004,'message':'Unknown Guild'})
                await open_preview()
                self.assertIn('Could not verify the old account',ctx.followup.send.call_args.args[0])
                old_error=discord.NotFound(SimpleNamespace(status=404,reason='Not Found'),{'code':10007,'message':'Unknown Member'})
                with store.connect() as db:
                    db.execute("INSERT INTO member_restrictions(user_id,season,offenses,until_at) VALUES(101,'S9',1,datetime('now','+1 day'))")
                new_member.roles=restriction_roles[1:]
                await open_preview()
                self.assertIn('Give the new account these restriction roles before transferring: Loungeless.',ctx.followup.send.call_args.args[0])
                new_member.roles=restriction_roles
                registration=store.request_verify(202,'https://mkcentral.com/registry/players/profile?id=303')
                store.review(registration,998,True,'New Racer',mkc_country='JP')
                await open_preview()
                self.assertIn('already has a Lounge profile',ctx.followup.send.call_args.args[0])

                # The transfer planner's ledger checks have their own tests. Show the
                # staff preview of many reversed tables without approving this panel.
                plan_transfer=transfers.preview
                def preview_with_reversed_history(*args,**kwargs):
                    plan=plan_transfer(*args,**kwargs)
                    plan['replacement']['reversed_history']={'table_ids':list(range(41,51)),'queue_ids':[17,18],'cancelled_table_ids':[40]}
                    return plan
                with patch.object(transfers,'preview',side_effect=preview_with_reversed_history):
                    await callback(ctx,'101',new_member,explanation,replace_unused_profile=True)
                reversed_message=ctx.followup.send.call_args
                self.addCleanup(reversed_message.kwargs['view'].stop)
                self.assertTrue(reversed_message.kwargs['ephemeral'])
                self.assertIn('Registration to replace: **New Racer**',reversed_message.args[0])
                self.assertIn('Reversed tables (10): `#41`',reversed_message.args[0])
                self.assertIn('`#48`, and 2 more. Closed mogis: 2',reversed_message.args[0])
                self.assertIn('Cancelled, unrated tables kept (1): `#40`',reversed_message.args[0])
                self.assertNotIn('`#49`',reversed_message.args[0])
                self.assertIn('The original profile’s MMR stays in place.',reversed_message.args[0])
                apply.assert_not_called()

                await callback(ctx,'101',new_member,explanation,replace_unused_profile=True)
                replacement_message=ctx.followup.send.call_args
                self.assertTrue(replacement_message.kwargs['ephemeral'])
                self.assertIn('Unused registration to replace: **New Racer**',replacement_message.args[0])
                self.assertIn('Final Lounge name: **Lounge Racer**. Final MKCentral ID: `303`',replacement_message.args[0])
                self.assertIn('automatic MKCentral flag (`JP`) will carry over',replacement_message.args[0])
                self.addCleanup(replacement_message.kwargs['view'].stop)

                private_reason='Staff flag evidence in a private ticket'
                set_country(store,202,'CA',997,private_reason)
                await callback(ctx,'101',new_member,explanation,review_flag_history=True)
                self.assertIn('replace_unused_profile',ctx.followup.send.call_args.args[0])
                await callback(ctx,'101',new_member,explanation,replace_unused_profile=True)
                blocked_message=ctx.followup.send.call_args
                self.assertIn('flag history',blocked_message.args[0])
                self.assertNotIn('view',blocked_message.kwargs)
                apply.assert_not_called()

                await callback(ctx,'101',new_member,explanation,replace_unused_profile=True,review_flag_history=True)
                reviewed_message=ctx.followup.send.call_args
                self.addCleanup(reviewed_message.kwargs['view'].stop)
                self.assertTrue(reviewed_message.kwargs['ephemeral'])
                self.assertIn('Final flag: `CA`. The replacement account’s saved flag choice carries over.',reviewed_message.args[0])
                self.assertIn('flag history will stay in the transfer audit',reviewed_message.args[0])
                self.assertNotIn(private_reason,reviewed_message.args[0])
                self.assertNotIn('automatic MKCentral flag',reviewed_message.args[0])

                set_country(store,101,'-',997,'Retain the original profile’s deliberate flag clear')
                await callback(ctx,'101',new_member,explanation,replace_unused_profile=True,review_flag_history=True)
                cleared_message=ctx.followup.send.call_args
                self.assertIn('Final flag: no flag. The original profile’s saved flag choice stays.',cleared_message.args[0])
                view=cleared_message.kwargs['view']
                self.addCleanup(view.stop)
                await view.children[0].callback(interaction)
                apply.assert_called_once()
                self.assertEqual(apply.call_args.args[:4],(101,202,999,explanation))
                self.assertIs(apply.call_args.kwargs['replace_unused_profile'],True)
                self.assertIs(apply.call_args.kwargs['review_flag_history'],True)
                drain.assert_awaited_once()
                result=interaction.edit_original_response.call_args.kwargs['content']
                self.assertIn('Account transfer #',result)
                self.assertIn('Pending: old account cleanup, new account role and nickname synchronization',result)
                await view.children[0].callback(interaction)
                apply.assert_called_once()
                with store.connect() as db:
                    players=db.execute('SELECT user_id,name,mkc_id FROM players').fetchall()
                    self.assertEqual([tuple(player) for player in players],[(202,'Lounge Racer',303)])
                    self.assertEqual(tuple(db.execute('SELECT user_id,country_code FROM player_countries').fetchone()),(202,''))

        await self.construct('production',exercise)

    async def test_real_member_options_and_new_ui_components(self):
        import discord
        await self.construct('lab')
        commands={c.name:c for c in self.built_bot.pending_application_commands}
        for name in ('v2strike','v2mmrdeduct','v2stats','v2reduceloss','v2unstrike','v2setname','v2fixroles','v2strikes'):
            option=next(o for o in commands[name].options if o.name=='member')
            self.assertEqual(option.input_type,discord.SlashCommandOptionType.user)
        formats=next(o for o in commands['v2table'].options if o.name=='format_size')
        self.assertEqual([c.value for c in formats.choices],[1,2,3,4])
        self.assertIn('Correct table',commands)
        self.assertIn('Report table issue',commands)
        from v2.review_ui import TextModal,ChoiceView,ActionView
        async def noop(*args):pass
        modal=TextModal('Scores',[dict(label='Scores',value='Player 82',style=discord.InputTextStyle.long,max_length=1000)],lambda i:True,noop)
        self.assertEqual(len(modal.children),1)
        self.assertEqual(len(ChoiceView(1,lambda i:True,[discord.SelectOption(label='Review',value='1')],noop).children),1)
        self.assertEqual(len(ActionView('Enter scores',lambda i:True,noop).children),1)
