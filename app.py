import os
import json
import re
from flask import Flask, request, jsonify
from flask_cors import CORS
import yt_dlp

app = Flask(__name__)
CORS(app)


@app.route('/', methods=['GET'])
def health():
    return jsonify({'status': 'ok', 'service': 'soundscript-api'})


@app.route('/api/extract', methods=['POST'])
def extract():
    data = request.get_json()
    if not data or 'url' not in data:
        return jsonify({'success': False, 'error': 'Missing url'}), 400

    url = data['url']
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        formats = info.get('formats', [])
        # Filter pure audio formats: acodec != 'none' and vcodec == 'none'
        audio_formats = [
            f for f in formats
            if f.get('acodec', 'none') != 'none' and f.get('vcodec', 'none') == 'none'
        ]

        if not audio_formats:
            # Fallback: best audio from mixed formats
            audio_formats = [
                f for f in formats
                if f.get('acodec', 'none') != 'none'
            ]

        if not audio_formats:
            return jsonify({'success': False, 'error': 'No audio formats found'}), 404

        # Sort by abr descending, handle None
        audio_formats.sort(key=lambda f: f.get('abr') or 0, reverse=True)
        best = audio_formats[0]

        return jsonify({
            'success': True,
            'audio_url': best.get('url'),
            'title': info.get('title'),
            'duration': info.get('duration'),
            'thumbnail': info.get('thumbnail'),
            'uploader': info.get('uploader'),
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _parse_json3(raw):
    """Parse yt-dlp json3 subtitle format into [{start, end, text}]."""
    try:
        data = json.loads(raw)
        events = data.get('events', [])
        result = []
        for event in events:
            segs = event.get('segs')
            if not segs:
                continue
            text = ''.join(s.get('utf8', '') for s in segs).strip()
            if not text or text == '\n':
                continue
            start_ms = event.get('tStartMs', 0)
            dur_ms = event.get('dDurationMs', 0)
            result.append({
                'start': start_ms / 1000,
                'end': (start_ms + dur_ms) / 1000,
                'text': text,
            })
        return result
    except Exception:
        return []


def _parse_vtt(raw):
    """Parse WebVTT subtitle format into [{start, end, text}]."""
    def ts_to_sec(ts):
        parts = ts.strip().replace(',', '.').split(':')
        if len(parts) == 3:
            h, m, s = parts
            return int(h) * 3600 + int(m) * 60 + float(s)
        elif len(parts) == 2:
            m, s = parts
            return int(m) * 60 + float(s)
        return 0

    result = []
    blocks = re.split(r'\n\n+', raw.strip())
    for block in blocks:
        lines = block.strip().splitlines()
        # Find the timing line
        timing_idx = None
        for i, line in enumerate(lines):
            if '-->' in line:
                timing_idx = i
                break
        if timing_idx is None:
            continue
        timing = lines[timing_idx]
        parts = timing.split('-->')
        if len(parts) != 2:
            continue
        start = ts_to_sec(parts[0].strip())
        end_raw = parts[1].strip().split()[0]
        end = ts_to_sec(end_raw)
        text_lines = lines[timing_idx + 1:]
        text = ' '.join(
            re.sub(r'<[^>]+>', '', l).strip()
            for l in text_lines
            if l.strip() and not l.startswith('NOTE')
        ).strip()
        if text:
            result.append({'start': start, 'end': end, 'text': text})
    return result


@app.route('/api/subtitles', methods=['POST'])
def subtitles():
    data = request.get_json()
    if not data or 'url' not in data:
        return jsonify({'success': False, 'error': 'Missing url'}), 400

    url = data['url']
    preferred_langs = ['zh-Hans', 'zh-Hant', 'zh', 'en', 'ja']

    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'writesubtitles': True,
        'writeautomaticsub': True,
        'subtitlesformat': 'json3/vtt/best',
        'subtitleslangs': preferred_langs,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        all_subs = {}
        # Merge manual and automatic subs
        all_subs.update(info.get('subtitles', {}))
        for lang, entries in info.get('automatic_captions', {}).items():
            if lang not in all_subs:
                all_subs[lang] = entries

        # Pick best language
        chosen_lang = None
        for lang in preferred_langs:
            if lang in all_subs:
                chosen_lang = lang
                break
        if not chosen_lang and all_subs:
            chosen_lang = next(iter(all_subs))

        if not chosen_lang:
            return jsonify({'success': False, 'error': 'No subtitles available'}), 404

        entries = all_subs[chosen_lang]
        parsed = []

        for entry in entries:
            fmt = entry.get('ext', '')
            sub_url = entry.get('url', '')
            if not sub_url:
                continue

            import urllib.request
            try:
                with urllib.request.urlopen(sub_url, timeout=10) as resp:
                    raw = resp.read().decode('utf-8', errors='replace')
            except Exception:
                continue

            if fmt == 'json3' or 'json' in fmt:
                parsed = _parse_json3(raw)
            elif fmt in ('vtt', 'webvtt'):
                parsed = _parse_vtt(raw)

            if parsed:
                break

        return jsonify({
            'success': True,
            'subtitles': parsed,
            'language': chosen_lang,
            'count': len(parsed),
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
