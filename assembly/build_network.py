#!/usr/bin/env python3
"""Build a citation network for the essay "Debates of the Platonic Representation
Hypothesis" (Wang et al., 2026) and the readings it cites.

Nodes: the essay (id 0), every entry in prh-debates/README.md, and Huh et al. (2024),
which the essay cites but the README does not list.

Edges (source cites target) are the union of:
  * OpenAlex `referenced_works` (each node is matched to every OpenAlex work with the
    same title, which covers arXiv and published versions), and
  * full-text matching: other nodes' arXiv ids and titles found in each node's PDF
    (or, for blog posts, the HTML).

Outputs: nodelist.csv, edgelist.csv, papers/{id}_{authors}_{year}.pdf.
Uses the standard library only, plus `pdftotext` (poppler). Downloads are cached in cache/.

Run from anywhere:  python3 assembly/build_network.py
"""

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # repo root (this file is in assembly/)
README = ROOT / "prh-debates" / "README.md"
ESSAY_PDF = ROOT / "prh-debates" / "prh-debates.pdf"
PAPERS = ROOT / "papers"
CACHE = ROOT / "cache"
UA = "Mozilla/5.0 (compatible; prh-citation-network/0.1)"

ESSAY = {
    "title": "Debates of the Platonic Representation Hypothesis",
    "authors": "Wang et al.",
    "year": "2026",
    "url": "https://github.com/sophicle/prh-debates",
    "kind": "paper",
    "abstract": (
        "Perhaps the most thrilling aspect of scientific research is debate. When a work "
        "stirs dissent, it catalyzes the community to make progress and resolve the "
        "disagreement. Such debates have recently unfolded around the Platonic "
        "Representation Hypothesis (PRH), proposed by Huh et al. (2024)—a position that "
        "beneath the diversity of neural networks lies an emerging commonality: Neural "
        "networks, trained with different objectives on different data and modalities, "
        "are converging to a shared statistical model of reality in their representation "
        "spaces. Since its release, PRH has sparked widespread interest and intense "
        "dispute over both the evidence for convergence and what such convergence would "
        "even mean. Consequently, a growing body of work has formalized its claims, "
        "expanded its empirical evidence, and challenged its interpretations. In this "
        "perspective essay, we examine the primary debates that have followed, tracing "
        "how our understanding of the hypothesis has evolved from then to now."
    ),
}
HUH = {
    "title": "Position: The Platonic representation hypothesis",
    "authors": "Huh et al.",
    "year": "2024",
    "url": "https://arxiv.org/abs/2405.07987",
}

BOOK_HOSTS = ("books.google", "penguinrandomhouse", "darwin-online", "jcf.org", "cambridge.org")
BLOG_HOSTS = ("hazyresearch", "lesswrong")

# Extra PDF locations for non-arXiv papers, tried before OpenAlex's pdf_url locations.
PDF_OVERRIDES = {
    "nature.com/articles/": lambda u: u.rstrip("/") + ".pdf",
    "mdpi.com/": lambda u: u.rstrip("/") + "/pdf",
    "doi.org/10.1007/": lambda u: "https://link.springer.com/content/pdf/" + u.split("doi.org/")[1] + ".pdf",
}


# title -> (first words, last words) of the abstract in the node's PDF text
PDF_ABSTRACT_SPANS = {
    "The nature of the last universal common ancestor and its impact on the early "
    "Earth system": ("The nature of the last universal common ancestor (LUCA)",
                     "modestly productive early ecosystem."),
    # hand-added PDFs: an explicit abstract, publisher blurb, or the post's own summary
    "An information-geometric view of the Platonic representation hypothesis": (
        "The Platonic Representation Hypothesis suggests",
        "grows exponentially with dataset size."),
    "Spinoza's Ethics: An introduction": (
        "Spinoza\u2019s Ethics is one of the most remarkable",
        "specialists in early modern philosophy."),
    "Palm Sunday: An autobiographical collage": (
        "In *Palm Sunday*, Kurt Vonnegut offers", "lasting impression on the reader."),
    "Testing the natural abstraction hypothesis: Project intro": (
        "The natural abstraction hypothesis says that",
        "test the natural abstraction hypothesis in the real world."),
    "Plato's key": (
        "The Platonic Representation Hypothesis (PRH) posits",
        "(Fig. 1)."),
}

# Fetched "abstracts" that are not abstracts (book text or a stray review fragment).
DISCARD_FETCHED_ABSTRACT = {
    "On the origin of species by means of natural selection, or the preservation of "
    "favoured races in the struggle for life",
    "Advaita Vedānta: A philosophical reconstruction",
}

# Hand-added PDFs that stand in for a work that couldn't be found (a paper about it,
# an encyclopedia entry, a commercial summary). They are kept in papers/, but their
# text is not the cited work's, so it is not mined for outgoing citations.
SUBSTITUTE_PDFS = {
    "Hua-yen Buddhism: The jewel net of Indra",      # Wu (2024), "Reflections in the Jeweled Net of Indra"
    "What is scientific realism?",                   # SEP entry "Scientific Realism"
    "Palm Sunday: An autobiographical collage",      # Bookey chapter summary + quotes
}


# ---------------------------------------------------------------- helpers

def fold(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def norm(s):
    """Lowercase ASCII letters/digits only: robust to case, punctuation, line breaks."""
    return re.sub(r"[^a-z0-9]", "", fold(s).lower())


def http_get(url, tries=4, timeout=60):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(5 * (i + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if i < tries - 1:
                time.sleep(5 * (i + 1))
                continue
            raise


def is_pdf(path):
    return path.exists() and path.stat().st_size > 1000 and path.read_bytes()[:5] == b"%PDF-"


def arxiv_id(url):
    m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(v\d+)?", url or "")
    return (m.group(1), m.group(1) + (m.group(2) or "")) if m else (None, None)


def author_slug(authors):
    a = fold(authors).replace(".", "").strip()
    if a.endswith(" et al"):
        return a[: -len(" et al")].replace(" ", "") + "_et_al"
    return "_".join(p.strip().replace(" ", "") for p in a.split(" and "))


def first_surname(authors):
    return re.split(r" et al\.?| and ", authors)[0].strip()


# ---------------------------------------------------------------- 1. nodes

def parse_readme():
    entries = []
    link = re.compile(r"^- \[(?P<title>.+?)\]\((?P<url>[^)]+)\), (?P<authors>.+) \((?P<year>[^)]+)\)\s*$")
    plain = re.compile(r"^- \*(?P<title>.+?)\*, (?P<authors>.+) \((?P<year>[^)]+)\)\s*$")
    debates = []  # README "## " section headings, one per debate, in order
    for line in README.read_text().splitlines():
        if line.startswith("## "):
            debates.append(line[3:].strip())
            continue
        m = link.match(line) or plain.match(line)
        if m:
            d = m.groupdict()
            d.setdefault("url", None)
            d["debate_id"] = len(debates)  # 1-based
            d["debate"] = debates[-1]
            entries.append(d)
    return entries


def build_nodes():
    entries = parse_readme()
    if not any(arxiv_id(e["url"])[0] == "2405.07987" for e in entries):
        entries.append(dict(HUH))
    for e in entries:
        u = e["url"] or ""
        e["kind"] = ("book" if not u or any(h in u for h in BOOK_HOSTS)
                     else "blog" if any(h in u for h in BLOG_HOSTS) else "paper")
    entries.sort(key=lambda e: (norm(first_surname(e["authors"])),
                                e["year"], norm(e["title"])))
    nodes = [dict(ESSAY)] + entries
    for i, n in enumerate(nodes):
        n["id"] = i
        n["arxiv"], n["arxiv_v"] = arxiv_id(n.get("url"))
        n["year_int"] = int(n["year"]) if n["year"].isdigit() else None
        n["first_year"] = first_year(n)
        n.setdefault("abstract", "")
        # the essay and Huh et al. are not listed under any debate: -1 = unlabeled
        n.setdefault("debate_id", -1)
        n.setdefault("debate", "")
        year = n["year"].replace("c. ", "").replace(" ", "")
        n["fname"] = f"{i}_{author_slug(n['authors'])}_{year}.pdf"
    return nodes


# ---------------------------------------------------------------- 2. metadata

def fetch_arxiv_abstracts(nodes):
    ids = [n["arxiv"] for n in nodes if n["arxiv"]]
    cache = CACHE / "arxiv_meta.xml"
    if not cache.exists():
        url = ("https://export.arxiv.org/api/query?max_results=500&id_list="
               + ",".join(ids))
        cache.write_bytes(http_get(url))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    found = {}
    for entry in ET.fromstring(cache.read_bytes()).findall("a:entry", ns):
        aid, _ = arxiv_id(entry.findtext("a:id", "", ns))
        summary = entry.findtext("a:summary", "", ns)
        if aid and summary:
            found[aid] = " ".join(summary.split())
    for n in nodes:
        if n["arxiv"] in found:
            n["abstract"] = found[n["arxiv"]]
    missing = [n["arxiv"] for n in nodes if n["arxiv"] and n["arxiv"] not in found]
    if missing:
        print(f"  arXiv API returned no abstract for: {missing}")


def titles_match(a, b):
    a, b = norm(a), norm(b)
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 25 and (long_.startswith(short) or long_.endswith(short))


OPENALEX_KEY = os.environ.get("OPENALEX_API_KEY", "")
openalex_disabled = False


def openalex_works(node):
    """All OpenAlex works whose title matches the node (arXiv + published versions).

    Without OPENALEX_API_KEY, OpenAlex allows a small shared daily budget per IP; once
    it is spent the lookup is skipped (and nothing is cached, so a later run fills in).
    """
    global openalex_disabled
    cache = CACHE / "openalex" / f"{node['id']}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    if openalex_disabled:
        return []
    try:
        works = _openalex_query(node)
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 429):
            raise
        openalex_disabled = True
        print(f"  OpenAlex refused requests (HTTP {e.code}); skipping it for the rest of "
              "this run. Set OPENALEX_API_KEY to use it.")
        return []
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(works))
    return works


def _openalex_query(node):
    works = {}
    if node["year_int"] is not None:
        base = ("https://api.openalex.org/works?per-page=50"
                + (f"&api_key={OPENALEX_KEY}" if OPENALEX_KEY else "")
                + "&select=id,doi,title,publication_year,referenced_works,"
                "abstract_inverted_index,locations,ids&filter=")
        filters = []
        if node["arxiv"]:
            filters.append("doi:10.48550/arxiv." + node["arxiv"])
        # title.search needs every word, so also try each side of a colon
        # ("Position: The Platonic ..." is indexed as "The Platonic ...").
        for t in [node["title"], *node["title"].split(":")]:
            q = " ".join(re.sub(r"[^\w\s]", " ", fold(t)).split())
            if len(q) >= 20 or t == node["title"]:
                filters.append("title.search:" + urllib.parse.quote(q))
        for flt in dict.fromkeys(filters):
            for w in json.loads(http_get(base + flt))["results"]:
                arxiv_hit = flt.startswith("doi:")
                if (arxiv_hit or (w.get("title") and titles_match(w["title"], node["title"])
                                  and w.get("publication_year")
                                  and abs(w["publication_year"] - node["year_int"]) <= 3)):
                    works[w["id"]] = w
            time.sleep(0.2)
    return list(works.values())


def crossref_abstract(node):
    """Abstract from Crossref (JATS stripped), matched by title and year."""
    cache = CACHE / "crossref" / f"{node['id']}.json"
    if cache.exists():
        return json.loads(cache.read_text())["abstract"]
    abstract = ""
    if node["year_int"] is not None:
        url = ("https://api.crossref.org/works?rows=10&select=DOI,title,abstract,issued"
               "&query.bibliographic=" + urllib.parse.quote(fold(node["title"])))
        for item in json.loads(http_get(url))["message"]["items"]:
            title = (item.get("title") or [""])[0]
            year = ((item.get("issued") or {}).get("date-parts") or [[None]])[0][0]
            if (item.get("abstract") and titles_match(title, node["title"])
                    and year and abs(year - node["year_int"]) <= 3):
                text = re.sub(r"<[^>]+>", " ", item["abstract"])
                abstract = re.sub(r"^\s*Abstract\s+", "", " ".join(text.split()))
                break
        time.sleep(0.5)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"abstract": abstract}))
    return abstract


def inverted_to_text(inv):
    if not inv:
        return ""
    pos = sorted((p, w) for w, ps in inv.items() for p in ps)
    return " ".join(w for _, w in pos)


# ---------------------------------------------------------------- 3. PDFs

def download_pdfs(nodes):
    PAPERS.mkdir(exist_ok=True)
    for n in nodes:
        dest = PAPERS / n["fname"]
        n["pdf_path"] = ""
        # a PDF already in papers/, including ones added by hand under another name
        # (glob, not dest, so the path keeps the file's real case on case-insensitive disks)
        existing = sorted(PAPERS.glob(f"{n['id']}_*.pdf"))
        found = next((f for f in existing if is_pdf(f)), None)
        if found:
            n["pdf_path"] = f"papers/{found.name}"
            continue
        if n["id"] == 0:
            shutil.copy(ESSAY_PDF, dest)
            n["pdf_path"] = f"papers/{n['fname']}"
            continue
        if n["kind"] != "paper":
            continue
        candidates = []
        if n["arxiv"]:
            candidates.append(f"https://arxiv.org/pdf/{n['arxiv_v']}")
        else:
            u = n["url"]
            if u.lower().endswith(".pdf") or "/pdf" in u:
                candidates.append(u)
            for key, fn in PDF_OVERRIDES.items():
                if key in u:
                    candidates.append(fn(u))
            for w in n["openalex"]:
                for loc in w.get("locations") or []:
                    if loc.get("pdf_url"):
                        candidates.append(loc["pdf_url"])
        for url in dict.fromkeys(candidates):
            try:
                data = http_get(url, tries=2)
            except Exception as e:  # noqa: BLE001 - log and try the next location
                print(f"  [{n['id']}] {url}: {e}")
                continue
            finally:
                if "arxiv.org" in url:
                    time.sleep(3)  # arXiv asks for <= 1 request / 3 s
            if data[:5] == b"%PDF-":
                dest.write_bytes(data)
                n["pdf_path"] = f"papers/{n['fname']}"
                print(f"  [{n['id']}] saved {n['fname']}")
                break
            print(f"  [{n['id']}] {url}: not a PDF")
        if not n["pdf_path"]:
            print(f"  [{n['id']}] no PDF for: {n['title']}")


# ---------------------------------------------------------------- 4. edges

def node_text(n):
    """Full text of a node's PDF, plus the page HTML for blog posts (whose links carry
    arXiv ids that a printed PDF loses). Cached; refreshed when the PDF changes."""
    parts = []
    if n["pdf_path"]:
        pdf = ROOT / n["pdf_path"]
        cache = CACHE / "text" / (pdf.stem + ".txt")
        if not cache.exists() or cache.stat().st_mtime < pdf.stat().st_mtime:
            r = subprocess.run(["pdftotext", "-q", str(pdf), "-"],
                               capture_output=True, text=True, check=False)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(r.stdout)
        parts.append(cache.read_text())
    if n["kind"] == "blog":
        cache = CACHE / "text" / f"{n['id']}_html.txt"
        if not cache.exists():
            text = ""
            try:
                html = http_get(n["url"]).decode("utf-8", "replace")
                html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
                # keep hrefs so arXiv links are visible to the id matcher
                html = re.sub(r'(?i)href="([^"]+)"', r"> \1 <", html)
                text = re.sub(r"<[^>]+>", " ", html)
            except Exception as e:  # noqa: BLE001
                print(f"  [{n['id']}] blog fetch failed: {e}")
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(text)
        parts.append(cache.read_text())
    return "\n".join(parts)


def fulltext_edges(nodes):
    titles = {n["id"]: norm(n["title"]) for n in nodes}
    edges = set()
    for src in nodes:
        if src["title"] in SUBSTITUTE_PDFS:
            continue
        raw = node_text(src)
        if not raw:
            continue
        flat = norm(raw)
        for tgt in nodes:
            if tgt["id"] == src["id"]:
                continue
            # (a) arXiv id anywhere in the text
            if tgt["arxiv"] and re.search(
                    r"(?<![\d.])" + re.escape(tgt["arxiv"]) + r"(?!\d)", raw):
                edges.add((src["id"], tgt["id"]))
                continue
            # (b) title in the text, after removing longer node titles that contain it
            t = titles[tgt["id"]]
            text = flat
            for oid, other in titles.items():
                if oid != tgt["id"] and len(other) > len(t) and t in other:
                    text = text.replace(other, " ")
            if len(t) >= 20 and t in text:
                edges.add((src["id"], tgt["id"]))
                continue
            # (c) the part before / after a colon, only with the first author's
            #     surname close by (e.g. "The Platonic representation hypothesis")
            surname = norm(first_surname(tgt["authors"]))
            for part in tgt["title"].split(":"):
                p = norm(part)
                if len(p) < 20 or p == t:
                    continue
                for m in re.finditer(re.escape(p), text):
                    if surname in text[max(0, m.start() - 300):m.start()]:
                        edges.add((src["id"], tgt["id"]))
                        break
    return edges


def first_year(n):
    """Year the work first appeared. arXiv ids start with the YYMM of the first version
    (2305.06329 = May 2023), which can precede the venue year in the bibliography;
    everything else uses the bibliography year, with BC years negative (Plato = -375)."""
    if n["arxiv"]:
        return 2000 + int(n["arxiv"][:2])
    y = int(re.sub(r"\D", "", n["year"]))
    return -y if "BC" in n["year"] else y


def toposort_bins(n_nodes, edges):
    """Topological layer of each node (edges are citing -> cited).

    Bin 0 = cites nothing else in the network; otherwise 1 + the highest bin among the
    nodes it cites. Citation cycles (mutual citations between preprint revisions) are
    collapsed first: every node in a strongly connected component shares one bin.
    """
    adj = {v: [] for v in range(n_nodes)}
    for s, t in edges:
        adj[s].append(t)

    # Tarjan's SCC algorithm, iterative
    index, low, comp = {}, {}, {}
    stack, on_stack, counter, n_comp = [], set(), 0, 0
    for root in range(n_nodes):
        if root in index:
            continue
        work = [(root, iter(adj[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            v, it = work[-1]
            w = next(it, None)
            if w is not None:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, iter(adj[w])))
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp[w] = n_comp
                    if w == v:
                        break
                n_comp += 1

    # longest-path layering on the (acyclic) component graph
    cites = {c: set() for c in range(n_comp)}
    for s, t in edges:
        if comp[s] != comp[t]:
            cites[comp[s]].add(comp[t])
    level = {}
    for c in range(n_comp):  # Tarjan emits components in reverse topological order:
        level[c] = 1 + max((level[d] for d in cites[c]), default=-1)  # cited ones first
    cycles = [sorted(v for v in comp if comp[v] == c) for c in range(n_comp)
              if sum(1 for v in comp if comp[v] == c) > 1]
    return {v: level[comp[v]] for v in range(n_nodes)}, cycles


def openalex_edges(nodes):
    owner = {}
    for n in nodes:
        for w in n["openalex"]:
            owner[w["id"]] = n["id"]
    edges = set()
    for n in nodes:
        for w in n["openalex"]:
            for ref in w.get("referenced_works") or []:
                if ref in owner and owner[ref] != n["id"]:
                    edges.add((n["id"], owner[ref]))
    return edges


# ---------------------------------------------------------------- main

def main():
    CACHE.mkdir(exist_ok=True)
    nodes = build_nodes()
    print(f"{len(nodes)} nodes")

    print("Fetching arXiv abstracts ...")
    fetch_arxiv_abstracts(nodes)

    print("Matching nodes to OpenAlex works ...")
    for n in nodes:
        n["openalex"] = openalex_works(n)
        if not n["abstract"]:
            for w in n["openalex"]:
                n["abstract"] = inverted_to_text(w.get("abstract_inverted_index"))
                if n["abstract"]:
                    break
    unmatched = [n["id"] for n in nodes if not n["openalex"]]
    print(f"  {len(nodes) - len(unmatched)} matched; unmatched ids: {unmatched}")

    for n in nodes:
        if n["title"] in DISCARD_FETCHED_ABSTRACT:
            n["abstract"] = ""

    print("Filling missing abstracts from Crossref ...")
    for n in nodes:
        if not n["abstract"] and n["title"] not in DISCARD_FETCHED_ABSTRACT:
            n["abstract"] = crossref_abstract(n)

    print("Downloading PDFs ...")
    download_pdfs(nodes)

    # Abstracts neither arXiv nor Crossref has, cut from the node's own PDF text.
    for n in nodes:
        span = PDF_ABSTRACT_SPANS.get(n["title"])
        if span and not n["abstract"] and n["pdf_path"]:
            flat = " ".join(node_text(n).split()).replace("­", "")
            i = flat.find(span[0])
            j = flat.find(span[1], i)
            if i >= 0 and j >= 0:
                n["abstract"] = flat[i:j + len(span[1])]

    print("Building edges ...")
    e_oa = openalex_edges(nodes)
    e_ft = fulltext_edges(nodes)
    e_essay = {(0, n["id"]) for n in nodes[1:]}
    edges = sorted(e_oa | e_ft | e_essay)
    bins, cycles = toposort_bins(len(nodes), edges)
    for n in nodes:
        n["toposort_bin"] = bins[n["id"]]

    with open(ROOT / "nodelist.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "title", "abstract", "pdf_path", "debate_id", "debate",
                    "year", "toposort_bin"])
        for n in nodes:
            w.writerow([n["id"], n["title"], n["abstract"], n["pdf_path"],
                        n["debate_id"], n["debate"], n["first_year"], n["toposort_bin"]])
    with open(ROOT / "edgelist.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target"])
        w.writerows(edges)
    with open(CACHE / "edge_evidence.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target", "openalex", "fulltext", "essay_bibliography"])
        for e in edges:
            w.writerow([*e, int(e in e_oa), int(e in e_ft), int(e in e_essay)])

    # ---- summary
    print(f"\n{len(nodes)} nodes, {len(edges)} edges "
          f"(OpenAlex {len(e_oa)}, full text {len(e_ft)}, "
          f"both {len(e_oa & e_ft)}, essay bibliography {len(e_essay)})")
    no_pdf = [n for n in nodes if not n["pdf_path"]]
    print(f"{len(nodes) - len(no_pdf)} PDFs; without PDF:")
    for n in no_pdf:
        print(f"  {n['id']:>3} [{n['kind']}] {n['authors']} ({n['year']}): {n['title']}")
    no_abs = [n["id"] for n in nodes if not n["abstract"]]
    print(f"nodes without abstract: {no_abs}")
    by_id = {n["id"]: n for n in nodes}
    back = [(s, t) for s, t in edges if by_id[s]["first_year"] < by_id[t]["first_year"]]
    print(f"edges citing a node that first appeared later: {len(back)} {back}")
    print(f"citation cycles (share a toposort bin): {cycles}")
    counts = {}
    for n in nodes:
        counts[n["toposort_bin"]] = counts.get(n["toposort_bin"], 0) + 1
    print("nodes per toposort bin:", dict(sorted(counts.items())))
    indeg = {}
    for _, t in edges:
        indeg[t] = indeg.get(t, 0) + 1
    print("top in-degree:")
    for t, d in sorted(indeg.items(), key=lambda x: -x[1])[:8]:
        print(f"  {d:>3}  {t}: {by_id[t]['authors']} ({by_id[t]['year']})")


if __name__ == "__main__":
    sys.exit(main())
