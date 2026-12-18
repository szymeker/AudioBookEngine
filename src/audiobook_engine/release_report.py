"""Write subtitles and a local human-readable release QC report."""

from html import escape
from pathlib import Path

from audiobook_engine.build import SILENCE_DBFS, SILENCE_SECONDS
from audiobook_engine.mixer import FRAMES_PER_MS, SAMPLE_RATE


def _srt_time(milliseconds: int) -> str:
    seconds, ms = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"


def write_subtitles(path: Path, events: dict[str, dict], timeline: dict) -> None:
    lines = []
    ordered = sorted(timeline["events"], key=lambda cue: cue["start_frame"])
    for cue in ordered:
        if cue["type"] not in ("dialogue", "recording"):
            continue
        event = events[cue["id"]]
        start = cue["start_frame"] // FRAMES_PER_MS
        end = (cue["end_frame"] + FRAMES_PER_MS - 1) // FRAMES_PER_MS
        name = " ".join(event["resolved_character"]["name"].splitlines())
        text = event["text"] if cue["type"] == "dialogue" else event["transcript"]
        speech = "\n".join(line for line in text.splitlines() if line.strip())
        subtitle = escape(f"{name}: {speech}", quote=False)
        lines.append(f"{len(lines) + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n{subtitle}\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def review_silence(report: dict, events: dict[str, dict], timeline: dict) -> None:
    intentional = []
    for cue in timeline["events"]:
        start, end = cue["start_frame"], cue["end_frame"]
        if cue["type"] == "pause":
            intentional.append((start, end, cue["id"], "scripted pause"))
        elif cue.get("mode") == "sequential":
            delay = events[cue["id"]]["delay_ms"] * FRAMES_PER_MS
            if delay:
                intentional.append((start - delay, start, cue["id"], "cue delay"))
            if cue["cursor_after_frame"] > end:
                intentional.append((end, cue["cursor_after_frame"], cue["id"], "trailing pause"))
    intentional.sort()
    unexplained = []
    minimum = round(SILENCE_SECONDS * SAMPLE_RATE)
    for first, last in report.pop("detected_silences"):
        start = max(0, first)
        end = min(last, timeline["total_frames"])
        for left, right, _, _ in intentional:
            if left >= end:
                break
            if right <= start:
                continue
            if left - start >= minimum:
                unexplained.append((start, left))
            start = max(start, right)
        if end - start >= minimum:
            unexplained.append((start, end))
    report["silence_review"] = {
        "threshold_dbfs": SILENCE_DBFS,
        "minimum_seconds": SILENCE_SECONDS,
        "intentional_intervals": [
            {"start_frame": start, "end_frame": end, "cue": cue, "reason": reason}
            for start, end, cue, reason in intentional
        ],
        "unexplained_intervals": [{"start_frame": start, "end_frame": end} for start, end in unexplained],
    }


def _items(contents) -> str:
    return "".join(f"<li>{escape(item)}</li>" for item in contents)


def _interval(cue: dict) -> str:
    return f'{cue["start_frame"] / SAMPLE_RATE:.3f}–{cue["end_frame"] / SAMPLE_RATE:.3f} s'


def write_html_report(path: Path, report: dict) -> None:
    title = f'{report["episode"]} release QC'
    audio = report.get("audio", {})
    audio_rows = "".join(
        f'<tr><th scope="row">{escape(name)}</th><td>{item["frames"]}</td>'
        f'<td>{item["integrated_lufs"]}</td><td>{item["true_peak_dbtp"]}</td></tr>'
        for name, item in audio.items()
    )
    silence = report.get("silence_review", {})
    intervals = _items(
        f'{_interval(cue)} · {cue["cue"]} ({cue["reason"]})' for cue in silence.get("intentional_intervals", [])
    )
    gaps = _items(_interval(cue) for cue in silence.get("unexplained_intervals", []))
    warnings = _items(report.get("warnings", []))
    error = f'<h2>Failure</h2><pre>{escape(report["error"])}</pre>' if "error" in report else ""
    duration = f'<p>Runtime {report["duration_seconds"]:.3f} s</p>' if "duration_seconds" in report else ""
    path.write_text(
        f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>{escape(title)}</title>
<style>
body {{font: 16px system-ui, sans-serif; max-width: 62rem; margin: 2rem auto; padding: 0 1rem}}
table {{border-collapse: collapse}} th, td {{padding: .4rem .8rem; border: 1px solid #bbb}}
pre {{white-space: pre-wrap}}
</style>
<h1>{escape(title)}</h1>
{duration}
{error}
<h2>Audio measurements</h2>
<table><thead><tr><th>File</th><th>Frames</th><th>Integrated (LUFS)</th><th>True peak (dBTP)</th></tr></thead>
<tbody>{audio_rows}</tbody></table>
<h2>Scripted pauses and delays</h2>
<ul>{intervals or '<li>None recorded</li>'}</ul>
<h2>Unexplained quiet intervals</h2>
<ul>{gaps or '<li>None flagged</li>'}</ul>
<h2>Warnings</h2>
<ul>{warnings or '<li>None recorded</li>'}</ul>
</html>
""",
        encoding="utf-8",
    )
