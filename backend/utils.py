"""
utils.py — Speech utilities
faster-whisper for STT, gTTS for TTS
"""
from faster_whisper import WhisperModel
from gtts import gTTS

# Use "base" for speed. Switch to "small" or "medium" for better accuracy.
model = WhisperModel("base", device="cpu")


def speech_to_text(audio_path: str) -> str:
    segments, _ = model.transcribe(audio_path)
    text = ""
    for segment in segments:
        text += segment.text
    return text.strip()


def text_to_speech(text: str, filename: str = "output.mp3") -> str:
    tts = gTTS(text)
    tts.save(filename)
    return filename
