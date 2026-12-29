# Jarvis Clips

Record the night in OBS. Afterwards, open the recording with this tool. It listens for "Jarvis, clip that", or grab, record, save and similar words, and cuts out the 30 seconds before each one. People can also ask for a length, from 10 seconds to 3 minutes. Nothing runs while playing. Other buttons make a clip longer or cut one from a typed time, join the clips into one video, and save just the sound, to tune the listening to real voices.

It runs on a Windows PC and is separate from the Jarvis bot, so it does not run on Railway. [READ ME.txt](READ%20ME.txt) has the steps for players.

Two small models do the listening, both on the PC. `jarvis_clip.onnx` spots "Jarvis" with a word like clip, grab, record or save, and `jarvis_length.onnx` works out the length and whether someone asked for just the voices. They were trained for this by fine-tuning the encoder of OpenAI's [Whisper](https://github.com/openai/whisper) base.en (MIT) on requests mixed with other talkers, game noise and up to 20 people. The sound of two real sessions was used as background so that ordinary talk and game noise do not set it off. Those recordings are not in this repository. The rest of the training sound came from:

- computer voices: [Piper](https://github.com/rhasspy/piper) with the VCTK and LibriTTS-R voices, and an [Australian voice set](https://huggingface.co/DataCraftsmanAustralia/piper-en_AU-librivox-medium) (CC BY 4.0)
- real voices: Australian, British, New Zealand and other speakers in [Common Voice](https://commonvoice.mozilla.org) (CC0), "Jarvis" from [Picovoice's wake word benchmark](https://github.com/Picovoice/wake-word-benchmark) (Apache-2.0), and "clip" and "that" from [Multilingual Spoken Words](https://mlcommons.org/datasets/multilingual-spoken-words/) (CC BY 4.0)
- people talking in the background: [AMI Meeting Corpus](https://groups.inf.ed.ac.uk/ami/corpus/) (CC BY 4.0)
- background noise: [ESC-50](https://github.com/karolpiczak/ESC-50) (CC BY-NC 3.0), so do not use the models commercially

Run the tests from this folder with `python -m unittest discover -s tests -t .`, after `pip install -r requirements.txt`.

`python build.py` makes `build/jarvis-clips.zip`, which holds everything including Python, so there is nothing to install.
