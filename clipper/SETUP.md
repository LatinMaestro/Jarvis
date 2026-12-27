# Setting up Jarvis Clips

Do parts 1 and 2 to get clips in Discord. Part 3 adds YouTube. Everything here is free.

## Part 1: get the PC ready

1. Unzip the `clipper` folder somewhere you will keep it, such as `Documents`.
2. Install Python 3.13 from <https://www.python.org/downloads/windows/>. On the first screen, tick **Add python.exe to PATH**.
3. Open OBS. Under **Help > Check for Updates**, make sure it is version 31 or newer.
4. In OBS, open **Tools > WebSocket Server Settings**, tick **Enable WebSocket server** and press **OK**. The password stays as it is. The clipper finds it by itself.

## Part 2: link Discord and OBS

1. In Discord on your PC, create a text channel for the clips.
2. Hover over the channel and click the cog (**Edit Channel**). Go to **Integrations > Webhooks > New Webhook**, click the new webhook, then **Copy Webhook URL**. Treat this link like a password, because anyone who has it can post in the channel.
3. Open Marvel Rivals and join a Discord call, so OBS can find both. Keep OBS open.
4. Double-click `setup.bat` in the `clipper` folder and paste the webhook link when it asks. The first run downloads the speech model, so it takes a few minutes.
5. Look at OBS. You should see your game, and the bars for **Rivals sound**, **Discord call** and your mic should move.
6. Double-click `test-clip.bat`. A 10-second clip should appear in the clips channel.
7. Double-click `post-commands.bat` to post the commands for the boys, then pin that message. Do this before the first real session, so everyone knows the call is being listened to and can end up in clips.

Setup adds a separate OBS profile and scene collection, both named **Jarvis Clips**. Your existing ones are not changed. Switch back to them in OBS's **Profile** and **Scene Collection** menus.

## Every time you play

1. Open OBS, Discord and Marvel Rivals.
2. Double-click `start.bat` and leave its window open.
3. Say "Jarvis, clip that". You hear a short beep when it catches a request, and the clip appears in the channel once it has uploaded.

You can also press Enter in the clipper's window to clip the last 30 seconds. Close the window to stop.

## Part 3: link the league's YouTube channel

You do this once. It takes about 15 minutes.

**Make the channel**

1. Create a new Google account just for the league at <https://accounts.google.com/signup>. You choose the password.
2. Signed in as that account, open <https://www.youtube.com>, click the profile picture and choose **Create a channel**.

**Let the clipper upload to it**

3. Still signed in as the league account, open <https://console.cloud.google.com/projectcreate>, name the project `Jarvis Clips` and create it. It does not need a payment card.
4. Open <https://console.cloud.google.com/apis/library/youtube.googleapis.com>, check that the Jarvis Clips project is selected at the top, and click **Enable**.
5. Open <https://console.cloud.google.com/auth/overview> and click **Get started**. Use `Jarvis Clips` as the app name, the league account's email for both email boxes, and **External** as the audience.
6. Open **Branding**, fill in these three boxes and save:
   - Application home page: `https://github.com/LatinMaestro/Jarvis/tree/main/clipper`
   - Privacy policy link: `https://github.com/LatinMaestro/Jarvis/blob/main/clipper/PRIVACY.md`
   - Authorised domains: `github.com`
7. Open **Audience**, click **Publish app** and confirm. This does not make any video public. It stops Google from ending the sign-in every 7 days.
8. Open **Clients > Create client**, choose **Desktop app**, and click **Create**. Click **Download JSON** straight away, because Google only offers it once. Move that file into the `clipper` folder. Do not share it.
9. Double-click `youtube.bat` and sign in as the league account. Google warns that it has not verified the app, which is expected for your own tool. Click **Advanced**, then **Go to Jarvis Clips**, and allow access.
10. The window shows a playlist link. Post it in the clips channel and pin it.

New clips are now uploaded as **unlisted** videos and added to that playlist. The boys need no login. Anyone with a link can watch, and the videos do not appear in search or on the channel page.

If **Publish app** stays greyed out, add the league account under **Audience > Test users** and carry on. Everything works, but you have to run `youtube.bat` again every 7 days.

**Optional: let someone help manage the channel.** In [YouTube Studio](https://studio.youtube.com), open **Settings > Permissions > Invite** and enter their own Google email. Nobody needs the league account's password.

## If something is wrong

Double-click `check.bat` first. It tests each part and says what to fix.

| Problem | Fix |
| --- | --- |
| The game is black in OBS | Close OBS, right-click it and choose **Run as administrator**. If it is still black, set Rivals to borderless window. |
| No game or call sound, or a silent bar in OBS | Open Rivals and Discord, then run `setup.bat` again. |
| It misses requests | Say "Jarvis, clip that" in one go. If people were shouting over it, say it again. |
| It makes clips nobody asked for | In `config.toml`, raise `sensitivity_threshold` a little, such as from 0.5 to 0.6. |
| It ignores a second request | It waits 30 seconds after each clip, so several people asking makes one clip. Change `cooldown_seconds` in `config.toml`. |
| The clip is 30 seconds when someone asked for longer | The length was drowned out by other voices, so it used the usual length. |
| A clip has your voice while you were muted | OBS records your mic even when Discord mutes it. Mute the mic in OBS too. |
| Clips look soft in Discord | Discord limits files to 20 MB on servers without boosts. The YouTube copy and the one in `Videos\Jarvis Clips` are full quality. On a boosted server, raise `upload_limit_mb` in `config.toml`. |

Full-quality clips stay in `Videos\Jarvis Clips` until you delete them.
