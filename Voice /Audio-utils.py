"""
Audio Processing Utilities for Multi-Language Translation and Voice Cloning.
Includes F0 pitch extraction, formant estimation, spectral morphing, and universal format decoding (WAV, WebM, MP3, etc.).
"""

import io
import math
import subprocess
import numpy as np
import soundfile as sf
import librosa
from scipy import signal
from scipy.ndimage import gaussian_filter1d
from pathlib import Path

# Get standalone ffmpeg binary from imageio_ffmpeg
try:
    import imageio_ffmpeg
    FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG_PATH = "ffmpeg"


def convert_bytes_to_wav_pcm(audio_bytes: bytes, target_sr=16000) -> bytes:
    """
    Universally converts any audio format (WebM, Opus, MP3, AAC, OGG, etc.)
    into 16-bit uncompressed PCM mono WAV using ffmpeg stream pipe.
    """
    cmd = [
        FFMPEG_PATH,
        "-y",
        "-loglevel", "error",
        "-i", "pipe:0",
        "-ac", "1",
        "-ar", str(target_sr),
        "-f", "wav",
        "pipe:1"
    ]
    proc = subprocess.run(
        cmd,
        input=audio_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True
    )
    return proc.stdout


def load_and_normalize_audio(audio_path_or_bytes, target_sr=16000):
    """
    Loads audio from a file path or in-memory bytes and resamples to target_sr mono.
    Supports WAV, WebM, MP3, OGG, M4A, etc. seamlessly.
    """
    raw_bytes = None
    if isinstance(audio_path_or_bytes, (str, Path)):
        p = Path(audio_path_or_bytes)
        with open(p, "rb") as f:
            raw_bytes = f.read()
    elif isinstance(audio_path_or_bytes, bytes):
        raw_bytes = audio_path_or_bytes
    else:
        # File-like object
        raw_bytes = audio_path_or_bytes.read()

    # Step 1: Attempt direct decoding with soundfile
    try:
        data, sr = sf.read(io.BytesIO(raw_bytes))
        if len(data.shape) > 1:
            data = np.mean(data, axis=1)
        if sr != target_sr:
            data = librosa.resample(data, orig_sr=sr, target_sr=target_sr)
        y = data
    except Exception:
        # Step 2: Fallback to FFmpeg stream pipe conversion (handles WebM, Opus, MP4, etc.)
        try:
            pcm_wav_bytes = convert_bytes_to_wav_pcm(raw_bytes, target_sr=target_sr)
            data, sr = sf.read(io.BytesIO(pcm_wav_bytes))
            if len(data.shape) > 1:
                data = np.mean(data, axis=1)
            y = data
        except Exception as ffmpeg_err:
            raise ValueError(f"Failed to decode audio with both soundfile and ffmpeg: {ffmpeg_err}")

    # Remove silent margins
    y_trimmed, _ = librosa.effects.trim(y, top_db=25)
    if len(y_trimmed) == 0:
        y_trimmed = y

    # Peak normalization to -1.0 to 1.0 with 3dB headroom
    max_val = np.max(np.abs(y_trimmed))
    if max_val > 0:
        y_norm = (y_trimmed / max_val) * 0.95
    else:
        y_norm = y_trimmed

    return y_norm, target_sr


def compute_smooth_spectral_envelope(audio, sr=24000, n_fft=2048, hop_length=512):
    """
    Computes a smoothed frequency-domain spectral envelope (vocal tract formants)
    using Long-Term Average Spectrum (LTAS) with Gaussian smoothing.
    """
    if len(audio) < n_fft:
        audio = np.pad(audio, (0, n_fft - len(audio)))
    D = np.abs(librosa.stft(audio, n_fft=n_fft, hop_length=hop_length))
    mean_spec = np.mean(D, axis=1) + 1e-6
    smooth_envelope = gaussian_filter1d(mean_spec, sigma=8.0)
    return smooth_envelope


def extract_speaker_profile(audio, sr=16000):
    """
    Extracts high-resolution acoustic speaker profile:
    - Fundamental frequency (F0) statistics (mean, median, std, pitch variation)
    - Spectral centroid (vocal brightness)
    - Smoothed vocal tract spectral envelope (formants / timbre signature)
    - Estimated gender & pitch classification
    """
    if len(audio) < sr * 0.5:
        # Audio too short, return defaults
        dummy_env = np.ones(1025, dtype=np.float32)
        return {
            "f0_mean": 160.0,
            "f0_std": 30.0,
            "f0_median": 155.0,
            "spectral_centroid": 1800.0,
            "estimated_gender": "male",
            "spectral_envelope": dummy_env
        }

    # Extract pitch (F0) using pyin
    f0, voiced_flag, voiced_probs = librosa.pyin(
        audio,
        fmin=librosa.note_to_hz('C2'),  # ~65 Hz
        fmax=librosa.note_to_hz('C7'),  # ~2093 Hz
        sr=sr
    )

    valid_f0 = f0[~np.isnan(f0) & (f0 > 50)]

    if len(valid_f0) > 0:
        f0_mean = float(np.mean(valid_f0))
        f0_std = float(np.std(valid_f0))
        f0_median = float(np.median(valid_f0))
    else:
        f0_mean = 160.0
        f0_std = 30.0
        f0_median = 155.0

    # Spectral Centroid (Timbre brightness)
    centroid = librosa.feature.spectral_centroid(y=audio, sr=sr)
    mean_centroid = float(np.mean(centroid))

    # Vocal tract spectral envelope
    spectral_envelope = compute_smooth_spectral_envelope(audio, sr=sr, n_fft=2048, hop_length=512)

    # Gender estimation based on fundamental frequency distribution
    if f0_mean < 155:
        estimated_gender = "male"
    elif f0_mean > 185:
        estimated_gender = "female"
    else:
        estimated_gender = "male" if mean_centroid < 2200 else "female"

    return {
        "f0_mean": round(f0_mean, 2),
        "f0_std": round(f0_std, 2),
        "f0_median": round(f0_median, 2),
        "spectral_centroid": round(mean_centroid, 2),
        "estimated_gender": estimated_gender,
        "spectral_envelope": spectral_envelope
    }


def compute_mel_spectrogram(audio, sr=16000, n_mels=80, n_fft=1024, hop_length=256):
    """
    Computes log-mel spectrogram for neural voice synthesis and encoder training.
    """
    mel = librosa.feature.melspectrogram(
        y=audio,
        sr=sr,
        n_fft=n_fft,
        hop_length=hop_length,
        n_mels=n_mels,
        fmin=50,
        fmax=sr // 2
    )
    log_mel = np.log(np.clip(mel, a_min=1e-5, a_max=None))
    return log_mel


def morph_voice_characteristics(source_audio, ref_profile, sr=24000):
    """
    Transforms synthesized target speech to match the reference speaker's
    vocal identity, pitch, and timbre:
    1. Harmonic / Percussive Separation (HPSS): Preserves natural unvoiced consonants
       (/s/, /t/, /k/, /p/, /th/) so speech does NOT sound metallic or robotic.
    2. Voiced Pitch Matching: Shifts only the harmonic vowel components to the speaker's F0.
    3. Vocal Tract Formant & Timbre Transfer: Applies an LTAS frequency transfer filter
       matching the reference speaker's vocal resonance and spectral envelope.
    4. Soft limiting and warm analog-style normalization.
    """
    src_profile = extract_speaker_profile(source_audio, sr=sr)
    target_f0 = ref_profile.get("f0_mean", 160.0)
    current_f0 = src_profile.get("f0_mean", 160.0)

    # Calculate semitone shift needed
    if current_f0 > 40 and target_f0 > 40:
        ratio = target_f0 / current_f0
        semitone_shift = 12.0 * math.log2(ratio)
        semitone_shift = max(-6.0, min(6.0, semitone_shift))
    else:
        semitone_shift = 0.0

    # 1. Harmonic-Percussive Separation
    # Unvoiced phonemes are kept intact to eliminate robotic buzzing
    if len(source_audio) > 512 and abs(semitone_shift) > 0.35:
        try:
            harm, perc = librosa.effects.hpss(source_audio, margin=(1.1, 1.1))
            harm_shifted = librosa.effects.pitch_shift(
                harm,
                sr=sr,
                n_steps=semitone_shift,
                bins_per_octave=24
            )
            # Recombine shifted vowels with crisp natural consonants
            processed_audio = harm_shifted + perc
        except Exception:
            processed_audio = source_audio.copy()
    else:
        processed_audio = source_audio.copy()

    # 2. Vocal Tract & Formant Timbre Reshaping (Spectral Envelope Matching)
    ref_env = ref_profile.get("spectral_envelope")
    if ref_env is not None and len(processed_audio) >= 2048:
        try:
            n_fft = 2048
            hop_length = 512
            syn_env = compute_smooth_spectral_envelope(processed_audio, sr=sr, n_fft=n_fft, hop_length=hop_length)

            # Resample ref_env if lengths differ
            if len(ref_env) != len(syn_env):
                ref_env = np.interp(
                    np.linspace(0, 1, len(syn_env)),
                    np.linspace(0, 1, len(ref_env)),
                    ref_env
                )

            # Compute formant transfer ratio with gentle compression exponent (0.60)
            transfer_ratio = (ref_env / (syn_env + 1e-6)) ** 0.60
            transfer_gain = transfer_ratio / np.mean(transfer_ratio)
            # Clip transfer gain to avoid excessive resonance spikes
            transfer_gain = np.clip(transfer_gain, 0.40, 2.40)

            # Apply transfer filter via STFT
            D = librosa.stft(processed_audio, n_fft=n_fft, hop_length=hop_length)
            D_filtered = D * transfer_gain[:, np.newaxis]
            processed_audio = librosa.istft(D_filtered, hop_length=hop_length, length=len(processed_audio))
        except Exception:
            pass

    # 3. Soft Limiter & Peak Normalization
    max_amp = np.max(np.abs(processed_audio))
    if max_amp > 0:
        processed_audio = (processed_audio / max_amp) * 0.94

    return processed_audio, semitone_shift


def save_audio_file(audio_data, file_path, sr=24000):
    """
    Saves numpy audio array to 16-bit PCM WAV.
    """
    sf.write(str(file_path), audio_data, sr, subtype='PCM_16')
    return str(file_path)
