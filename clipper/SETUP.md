# Setting up Jarvis Clips

Do parts 1 and 2 to get clips in Discord. Part 3 adds the end-of-night YouTube video. Everything here is free.

## Part 1: get the PC ready

1. Unzip the `clipper` folder somewhere you will keep it, such as `Documents`.
2. Install Python 3.13 from <https://www.python.org/downloads/windows/>. On the first screen, tick **Add python.exe to PATH**.
3. Open OBS. Under **Help > Check for Updates**, make sure it is version 31 or newer.
4. In OBS, open **Tools > WebSocket Server Settings**, tick **Enable WebSocket server** and press **OK**. The password stays as it is. The clipper finds it by itself.

## Part 2: link Discord and OBS

1. In Discord on your PC, create a text channel for the clips.
2. Hover over the channel and click the cog (**Edit Channel**). Go to **Integrations > Webhooks > New Webhook**, click the new webhook, then **Copy Webhook URL**. Treat this link like a password, because anyone who has it can post in the channel.
3. Open Marvel Rivals and join a Discord call, so OBS can find both. Keep OBS open.
4. Double-click `setup.bat` in the `clipper` folder and paste the webhook link when it asks. The first run installs what it needs, so it takes a few minutes.
5. Look at OBS. You should see your game, and the bars for **Rivals sound**, **Discord call** and your mic should move.
6. Double-click `test-clip.bat`. A 10-second clip should appear in the clips channel.
7. Double-click `post-commands.bat` to post the commands for the boys, then pin that message. To get a pop-up when Jarvis hears a request, each person sets the channel's notifications to **All Messages** (hold the channel on a phone, or right-click it on a PC). Do this before the first real session, so everyone knows the call is being listened to and can end up in clips.

Setup adds a separate OBS profile and scene collection, both named **Jarvis Clips**. Your existing ones are not changed. Switch back to them in OBS's **Profile** and **Scene Collection** menus.

## Every time you play

1. Open OBS, Discord and Marvel Rivals.
2. Double-click `start.bat` and leave its window open. OBS starts recording the whole session by itself, so you do not need to press **Start Recording**.
3. When someone says "Jarvis, clip that", you hear a short beep and the clips channel gets a message such as "Heard you. Clipping the last 30 seconds". A little later that message turns into the clip, with the game and call sound. The clip is also saved in the night's folder.

You can also press Enter in the clipper's window to clip the last 30 seconds.

**Playing by yourself.** The same commands work when you are not in a Discord call, or when Discord is closed. The beep tells you it heard you. Nothing is posted in Discord, and the clips stay in the night's folder. You do not need to switch anything. The clipper sees when you join or leave a call, and says so in its window. If it cannot tell, it keeps the clip in the folder and says that too.

"Jarvis, clip the audio" saves only the voices from the call and your mic, without the game sound or the video. It is posted as an MP3 and stays out of the night's video.

**When you finish for the night**

1. Close the game and the clipper's window. In OBS, press **Stop Recording**, then close OBS.
2. Double-click `end-of-night.bat`. It joins that night's clips in order into one video, uploads it to YouTube as unlisted, and posts the link in the clips channel. If you played alone all night, the link only shows in the window. Leave its window open until it says **Done**.

- **Where the clips are:** `Videos\Jarvis Clips`, in a folder named after the date the night started. A session that runs past midnight stays in one folder.
- **To leave a clip out:** delete it from that folder before you run `end-of-night.bat`.
- **Overlapping clips:** if two clips cover the same moment, the video shows it once.
- **If a clip could not be saved live:** `end-of-night.bat` cuts it from the full recording.
- **If the upload fails:** double-click it again. It does not join the clips a second time.
- **Without YouTube:** it still makes the video, and saves it in the night's folder.

**Disk space.** The recordings of the whole session are in `Videos\Jarvis Clips\Full recordings`. Expect very roughly 10 to 25 GB an hour. Nothing deletes them for you, so clear out old ones once you have the night's video. The clipper warns you when less than 100 GB is free. To save clips without recording the whole session, set `record_whole_session = false` in `config.toml`.

## Part 3: link the league's YouTube channel

You do this once. It takes about 15 minutes.

**Make the channel**

1. Create a new Google account just for the league at <https://accounts.google.com/signup>. You choose the password.
2. Signed in as that account, open <https://www.youtube.com>, click the profile picture and choose **Create a channel**.
3. Open <https://www.youtube.com/verify> and confirm a phone number. YouTube refuses videos over 15 minutes until you do this, and a whole night of clips can be longer than that.

**Let the clipper upload to it**

4. Still signed in as the league account, open <https://console.cloud.google.com/projectcreate>, name the project `Jarvis Clips` and create it. It does not need a payment card.
5. Open <https://console.cloud.google.com/apis/library/youtube.googleapis.com>, check that the Jarvis Clips project is selected at the top, and click **Enable**.
6. Open <https://console.cloud.google.com/auth/overview> and click **Get started**. Use `Jarvis Clips` as the app name, the league account's email for both email boxes, and **External** as the audience.
7. Open **Branding**, fill in these three boxes and save:
   - Application home page: `https://github.com/LatinMaestro/Jarvis/tree/main/clipper`
   - Privacy policy link: `https://github.com/LatinMaestro/Jarvis/blob/main/clipper/PRIVACY.md`
   - Authorised domains: `github.com`
8. Open **Audience**, click **Publish app** and confirm. This does not make any video public. It stops Google from ending the sign-in every 7 days.
9. Open **Clients > Create client**, choose **Desktop app**, and click **Create**. Click **Download JSON** straight away, because Google only offers it once. Move that file into the `clipper` folder. Do not share it.
10. Double-click `youtube.bat` and sign in as the league account. Google warns that it has not verified the app, which is expected for your own tool. Click **Advanced**, then **Go to Jarvis Clips**, and allow access.
11. The window shows a playlist link. Post it in the clips channel and pin it.

Each night's video is now uploaded as **unlisted** and added to that playlist. The boys need no login. Anyone with a link can watch, and the videos do not appear in search or on the channel page.

If **Publish app** stays greyed out, add the league account under **Audience > Test users** and carry on. Everything works, but you have to run `youtube.bat` again every 7 days.

**Optional: let someone help manage the channel.** In [YouTube Studio](https://studio.youtube.com), open **Settings > Permissions > Invite** and enter their own Google email. Nobody needs the league account's password.

## If something is wrong

Double-click `check.bat` first. It tests each part and says what to fix.

| Problem | Fix |
| --- | --- |
| The game is black in OBS | Close OBS, right-click it and choose **Run as administrator**. If it is still black, set Rivals to borderless window. |
| No game or call sound, or a silent bar in OBS | Open Rivals and Discord, then run `setup.bat` again. |
| It misses requests | Say "Jarvis, clip that" in one go. If people were shouting over it, say it again. |
| You asked for a clip in a call, but it was not posted | You were probably muted in Discord, which can look the same as not being in a call. The clip is in the night's folder. Unmute before you ask, or let someone else in the call ask. |
| It makes clips nobody asked for | In `config.toml`, raise `sensitivity_threshold` a little, such as from 0.5 to 0.6. |
| It ignores a second request | It waits 30 seconds after each clip, so several people asking makes one clip. Asking for a longer clip still works. Change `cooldown_seconds` in `config.toml`. |
| The clip is the wrong length | The length was hard to hear over other voices. If it is torn between two, it picks the longer one. The full recording still has everything. |
| A clip has your voice while you were muted | OBS records your mic even when Discord mutes it. Mute the mic in OBS too. |
| You do not want clips posted in Discord | Set `post_clips_to_discord = false` in `config.toml`. They are still saved for the night's video. To turn off the "Heard you" messages too, set `confirm_in_discord = false`. |
| An audio clip has game sound in it | Run `setup.bat` again, so OBS keeps the voices on their own sound track. |
| Clips look soft in Discord | Discord limits files to 20 MB on servers without boosts. The copy in `Videos\Jarvis Clips` is full quality. On a boosted server, raise `upload_limit_mb` in `config.toml`. |

Full-quality clips and night videos stay in `Videos\Jarvis Clips` until you delete them.

## Making it better at hearing your group

Each time it catches a request, it also saves the few seconds of voice around it in `Videos\Jarvis Clips\Request voices`. Those files stay on your PC. They are short recordings of the boys talking, so only send them to someone you trust to tune the detector. Files named `call` are from the call and `mic` is you. To turn this off, set `save_request_voices = false` in `config.toml`.

It cannot save requests it missed. If someone says it and nothing happens, note roughly when.
