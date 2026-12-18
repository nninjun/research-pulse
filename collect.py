"""Save one Hugging Face trending-papers snapshot per Korea calendar day."""

from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9), "KST")
LIMIT = 20
SOURCE = f"https://huggingface.co/api/daily_papers?sort=trending&limit={LIMIT}"
START = "<!-- BEGIN TRENDING -->"
END = "<!-- END TRENDING -->"


def fetch_papers():
    request = Request(SOURCE, headers={"Accept": "application/json", "User-Agent": "PaperTrendArchive/1.0"})
    with urlopen(request, timeout=30) as response:
        return parse_papers(json.load(response))


def public_url(value):
    if not isinstance(value, str) or any(character.isspace() for character in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    return value if parsed.scheme == "https" and parsed.hostname and not parsed.username else None


def metric(value):
    return value if type(value) is int and value >= 0 else None


def publication_date(value):
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except (ValueError, TypeError):
        return None


def parse_papers(payload):
    if not isinstance(payload, list) or not payload:
        raise ValueError("Hugging Face returned an empty or unexpected list")

    papers = []
    seen = set()
    for rank, row in enumerate(payload[:LIMIT], start=1):
        paper = row["paper"]
        paper_id = paper["id"].strip()
        title = " ".join(paper["title"].split())
        if not paper_id or not title or paper_id in seen:
            raise ValueError("Hugging Face returned a missing or duplicate paper")
        upvotes = paper.get("upvotes")
        if upvotes is not None and (type(upvotes) is not int or upvotes < 0):
            raise ValueError("Hugging Face returned an invalid upvote count")
        seen.add(paper_id)
        authors = [author["name"] for author in paper.get("authors") or []
                   if author.get("name") and not author.get("hidden")]
        keywords = [keyword for keyword in paper.get("ai_keywords") or [] if isinstance(keyword, str)]
        papers.append({"rank": rank, "id": paper_id, "title": title, "upvotes": upvotes,
                       "authors": authors, "published_on": publication_date(paper.get("publishedAt")),
                       "comments": metric(row.get("numComments")), "hf_ai_keywords": keywords,
                       "github_url": public_url(paper.get("githubRepo")),
                       "github_stars": metric(paper.get("githubStars")),
                       "project_url": public_url(paper.get("projectPage"))})
    return papers


def load_snapshot(path):
    return json.loads(path.read_text(encoding="utf-8"))


def appearance_streaks(day, papers, history):
    streaks = {paper["id"]: 1 for paper in papers}
    active = set(streaks)
    expected = day - timedelta(days=1)
    for path in reversed(history):
        if path.stem != expected.isoformat():
            break
        active.intersection_update(paper["id"] for paper in load_snapshot(path)["papers"])
        if not active:
            break
        for paper_id in active:
            streaks[paper_id] += 1
        expected -= timedelta(days=1)
    return streaks


def markdown_text(value):
    return re.sub(r"([\\`*_\[\]~])", r"\\\1", escape(" ".join(value.split())).replace("|", "&#124;"))


def paper_line(paper, days):
    title = markdown_text(paper["title"])
    headline = f"[{title}](https://huggingface.co/papers/{quote(paper['id'], safe='')})"
    authors = paper.get("authors") or []
    details = [f"{authors[0]}{' et al.' if len(authors) > 1 else ''}"] if authors else []
    if paper.get("published_on"):
        details.append(paper["published_on"])
    if comments := paper.get("comments"):
        details.append(f"{comments} comment{'s' if comments != 1 else ''}")
    if days > 1:
        details.append(f"{days} days on the list")
    metadata = [markdown_text(detail) for detail in details]
    for field, label in (("github_url", "Code"), ("project_url", "Project")):
        if url := public_url(paper.get(field)):
            encoded = quote(url, safe=":/?&=#%+@,;-._~")
            metadata.append(f"[{label}]({encoded})")
    return f"{headline}<br><sub>{' · '.join(metadata)}</sub>" if metadata else headline


def render(snapshot, path, previous, streaks):
    timestamp = datetime.fromisoformat(snapshot["captured_at"]).strftime("%Y-%m-%d %H:%M KST")
    rows = [f"Captured **{timestamp}**. [Snapshot JSON](snapshots/{path.name})"]
    if previous:
        rows.extend(["", f"Rank change is relative to the previous capture on **{previous['date']}**. "
                          "`New` marks a paper absent from that capture."])
    rows.extend(["", "| Rank | Paper | Rank change | Upvotes |", "| ---: | --- | ---: | ---: |"])
    prior_ranks = {paper["id"]: paper["rank"] for paper in previous["papers"]} if previous else {}
    for paper in snapshot["papers"]:
        paper_id = paper["id"]
        prior = prior_ranks.get(paper_id)
        change = "—"
        if prior is not None:
            difference = prior - paper["rank"]
            change = f"{difference:+d}" if difference else "0"
        elif previous:
            change = "New"
        upvotes = paper["upvotes"] if paper["upvotes"] is not None else "—"
        rows.append(f"| {paper['rank']} | {paper_line(paper, streaks[paper_id])} | {change} | {upvotes} |")
    return "\n".join(rows)


def write_atomically(path, content):
    with TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)


def collect(root, now):
    now = now.astimezone(KST)
    day = now.date()
    datestring = day.isoformat()
    snapshots = root / "snapshots"
    path = snapshots / f"{datestring}.json"
    readme = root / "README.md"
    original = readme.read_text(encoding="utf-8")
    before, start, rest = original.partition(START)
    _, end, after = rest.partition(END)
    if not start or not end:
        raise ValueError("README is missing its trending table markers")

    history = sorted(candidate for candidate in snapshots.glob("????-??-??.json") if candidate.stem < datestring)
    previous = load_snapshot(history[-1]) if history else None
    existing = path.exists()
    if existing:
        snapshot = load_snapshot(path)
    else:
        papers = fetch_papers()
        snapshot = {"date": datestring, "captured_at": now.isoformat(timespec="seconds"),
                    "source": SOURCE, "papers": papers}

    streaks = appearance_streaks(day, snapshot["papers"], history)
    table = render(snapshot, path, previous, streaks)
    updated = f"{before}{start}\n\n{table}\n\n{end}{after}"
    if not existing:
        snapshots.mkdir(exist_ok=True)
        write_atomically(path, json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    if updated != original:
        write_atomically(readme, updated)
    print(f"{'Reused' if existing else 'Saved'} {path.name} with {len(snapshot['papers'])} papers.")


if __name__ == "__main__":
    collect(ROOT, datetime.now(KST))
