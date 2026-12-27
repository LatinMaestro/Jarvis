# Jarvis Clips

Someone in the Discord call says "Jarvis, clip that", and the last 30 seconds of the game are saved and posted in a Discord channel, with game and call sound. They can also ask for a length, up to 3 minutes, or for just the voices. At the end of the night, one double-click joins the night's clips into one unlisted YouTube video.

It runs on one Windows PC next to OBS. It is separate from the Jarvis bot and does not run on Railway.

`jarvis_clip.onnx` is a small detector trained for the phrase "Jarvis, clip". It learned from computer-generated voices ([Piper](https://github.com/rhasspy/piper) with the VCTK and LibriTTS-R voices) mixed with other talkers and made-up game noise, not from recordings of players. Whisper then works out how long the clip should be.

- [Setup guide](SETUP.md)
- [What to say](COMMANDS.md)
- [Privacy](PRIVACY.md)

Run the tests with `python -m unittest discover -s tests -t .` from this folder.
