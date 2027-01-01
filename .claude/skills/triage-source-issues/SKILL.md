---
name: triage-source-issues
description: Work through many source issues of the GitHub tracker at once. Use to reduce the backlog, find duplicates, or check whether a batch of hosts is alive.
---

# Triaging the source backlog

Two labels on [the tracker](https://github.com/lncrawl/lightnovel-crawler/issues): `source` asks for a site,
`source-issue` reports a broken one. Much of a backlog can be answered without the network, so do that first.

## 1. Sort without the network

| Kind              | How you know                                         | What to do                                |
| ----------------- | ---------------------------------------------------- | ----------------------------------------- |
| already supported | a file for the host in `specs/` of `lncrawl/sources` | close, and name the file                  |
| duplicate         | another open issue names the same host               | close the newer one                       |
| dead host         | the probe says parked, no DNS, or refused            | propose turning it off in `disabled/`     |
| out of scope      | no stories, or no chapter list                       | close with the reason                     |
| real work         | the host answers and is not supported                | write the source                          |

- **Compare with the file names in `specs/` and `disabled/`**, which are the hosts. A text search for the address
  finds comments too, and counts too much. Stop if the list of files is empty: a relative path did that once.
- `"www.example.com".lstrip("www.")` strips letters, not a prefix. Use `removeprefix`.
- **Compare every host an issue names**, not only the first. Group issues that share any host.
- **What a site publishes is never a reason to close**, adult stories included. Fan fiction and forum threads with
  threadmarks count as novels.

## 2. Probe the rest

- **Go through the tor-pool exit, never direct.** A provider may answer `200` with a page of its own for a blocked
  domain, so a direct probe is wrong both ways.
- **Use one `ScraperService` for all hosts.** Several contradict each other and overwrite one memory file.
- Run each batch as a subprocess with a timeout, since a thread inside a browser cannot be stopped. Write each
  result to a JSONL file the moment it is there.
- Let errors show. An `except: pass` makes a wrong call look like a dead site.
- Keep what you learned about each host in a file outside the repository, and never probe one again that has a
  fresh row.

## 3. Write the sources

- One agent for each host, and only for hosts that answered. Each gets its own `SCRAPER_DATA_DIR`. The
  `many-sources` skill of `lncrawl/sources` has the rest.
- Work from saved pages, and check live once at the end. Do sites on the same platform together.

**Touch the tracker once, at the very end**, after the user agreed.
