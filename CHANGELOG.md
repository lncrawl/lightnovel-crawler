# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **You can list only the novels with unread chapters**, with a filter on the Novels page and a switch on the page of a library. The Novels page shows those that you have started, as it lists everything on the server. A library also shows those that you never opened.
- **The card of a novel shows how many chapters are unread**, in a library and on the Novels page while it lists only the unread ones. In a library, one that you have read to the end says so.
- **You can sign in to cindertl.com in a browser window**, instead of copying a token. Any site that keeps a bare token in its local storage can now offer this.
- **You can sign in to a site from your own browser when the server runs somewhere else**, with the new browser extension (experimental, in `extension/` of lncrawl-web). It hands over the one cookie or token that is the login, so nobody has to copy it out of the developer tools.
- **The browser of a user can open the pages that a site refuses the server**, with the same extension (experimental). It works for the downloads of that user, only on sites they allowed, and only while the web app is open. Turn on User Browsers in the settings for it. It is off by default, as everybody reads what a browser sends, and a user could send something false.
- **You can test a saved proxy in the settings.** The test shows the address that sites see, or why the proxy does not work.

### Changed

- **The Novels page shows two novels in a row on a phone**, as in a library. With three the cards were too small to read.
- **Updated** `lncrawl-scraper` to 1.23.2, or newer.

### Fixed

- **A site that refuses the server's own address is asked through your proxies.** Before, the request failed at once, and a tor-pool beside the direct connection was never tried.
- **An emoji that a WordPress site shows as a picture is text in the chapter.** Before, it was a picture that could not be downloaded. A chapter that is in the library already has to be downloaded again.
- **An e-book leaves out a picture that could not be downloaded.** Before, it showed a broken image with a code as its text.

## [4.19.1] - 2027-01-01

### Changed

- **The desktop app opens links to other sites in your own browser**, where you are signed in. Before, they opened in a window of the app, which shares nothing with your browser.

### Fixed

- **The desktop app ends when you close its window.** Running requests stop, and go on at the next start. Before, a busy app could run on unseen for minutes: it would not open again, as its profile was still in use, and it marked requests as failed that it could no longer run.

## [4.19.0] - 2027-01-01

### Added

- **The desktop app says why it cannot use its database, and what you can do about it.** For a database that a newer version has used it offers the update. One that does not answer can be tried again without closing the app. A command in a terminal gives the same reason, and asks how to go on. With `--noin`, in a script and in Docker it only ends.
- **The desktop app can have several profiles.** When it cannot start, **Create a new profile** opens an empty library in a folder that you choose, and the old one is not changed. From then on the app asks at the start which profile to open. Commands in a terminal use the last one, and `lncrawl profile` lists the profiles, adds one and switches between them.

### Changed

- **A sponsor can always sign in with GitHub.** Without an account they get one, and can set a password for it with **Forgot password?**. An account with an unconfirmed email address is confirmed, and keeps its password.
- **Requests use the database far less.** One for a thousand chapters is set up in a moment, and an app with nothing to do leaves the database alone.
- **Every tier has a priority of its own**, from Standard for Reader over Swift, Express and Priority to First class for Sage. The higher it is, the finer the card of a request looks. Before, Collector had that of Bookworm, and Scholar that of Sage.
- **The limits on requests are lower, and there is one for those that run.** Reader can have 3 open and 1 running, Bookworm 10 and 2, Collector 25 and 3, Scholar 100 and 5. The others wait as pending. Sage has no limit, and the app on your own computer has none either.
- **Reader and Bookworm can have fewer libraries.** Reader can have 15 with 50 novels each, and Bookworm 100 with 250. Nothing is taken away from those who have more.
- **Reaching a limit always opens the upgrade dialog.** Before, it opened only where a sponsorship gives a tier. On other servers it now says that an administrator can give one.
- **A chapter that you open to read never waits for your other requests**, and is not refused because of them.
- **A new request no longer waits for a long one of the same user or tier to end.** It starts when the next runner is free, and the one with the fewest chapters left goes on first. Before, a novel with hundreds of chapters held up everything after it.
- **Finding the next job stays quick when hundreds of thousands wait.** The first start after the update can take a minute longer on such a server.
- **A request that waits for a paused site shows as pending**, and not as running.
- **A request says when it waits for its site**, because other requests use it or because it is paused, and for how long. Without that it looked as if a lower tier went first, when a free runner took a request for another site.
- **Browser and proxy settings apply at once**, without a restart.
- **A running server looks for new sources by itself**, once a day. **Source Update Interval** in the scheduler settings changes how often.
- **Without internet, a command starts after 5 seconds**, and not after 15 or more.
- **Chapter pictures take about 5% less space**, with the same quality.
- **Capitals in an email address no longer matter** when you sign in, sign up or reset a password.
- **Each user can send 10 invitations an hour.** Administrators have no limit.
- **A pull request from the source editor no longer carries a code made from your email address**, which could be guessed from it.

### Fixed

- **`lncrawl config` works without the database**, so it can correct a wrong `database.url`.
- **The installed app makes e-books again for a title with a curly apostrophe, an accent or Chinese characters.** Since 4.16.0 it failed with `module 'text_unidecode' has no attribute 'unidecode'`, because the Windows, macOS and Linux builds left that module out.
- **A settings file with a mistake in it stops the start, and is named with the line of the mistake.** Before, the app went on with the default settings, so with a new and empty library.
- **Chapters from SpaceBattles, Sufficient Velocity, Questionable Questing and atsu.moe can be downloaded.** A novel from them that is in the library already has to be refreshed first.
- **A novel that reads from right to left stays that way when it is refreshed.** Before, its e-books turned to left to right.
- **Pictures that a chapter names by a relative address are no longer missing**, as on alvilda-tl.com. A chapter that is in the library already has to be downloaded again.
- **The icons of many more sites are shown.** They are fetched the way chapter pictures are, and found on the home page where the usual address has none.
- **Reaching the limit of novels in a library says so**, and so does a translator without quota. Before, both ended in a server error.
- **Deleting a novel or a user deletes all that belongs to them**, also with SQLite, the standard database. **Leftover records** in the cleanup on the Storage page removes what was left behind until now.
- **A novel with pictures can be added again after it was deleted**, or with a second address. Before, its chapters failed.
- **A user who wrote an announcement can be deleted.**
- **A search of all sources no longer loses results** when several sources answer at once.
- **A novel that is refreshed while its chapters download keeps the new title, cover and chapter count.**
- **Commands that start at the same time no longer crash on Windows**, and a settings file that cannot be written is named.
- **The reading history survives an update that is interrupted.**
- **A request always ends after one of its steps was canceled or deleted.** Before, it could go on forever. Those that were left behind end at the next start, as they would keep a new request of the same user from running.
- **The cleanup leaves long requests alone.** It takes a request as stuck only when nothing in it started or ended for 16 hours and no step of it is in the queue, and deletes old steps only from requests that ended.
- **Canceling a finished request no longer changes how it ended**, and deleting a request keeps others that were repeated from its steps.
- **A request for many chapters, volumes or novels goes on when one of them is gone.** Before, all of it failed.
- **Soft Restart no longer makes the same e-book twice at the same time.**
- **Two translations of a novel at the same time no longer fail.**
- **E-books can be made for titles of any length**, and one that is open in another program is named as the reason.
- **Changing the admin email and deleting the old admin account no longer signs everyone out.** The keys that protect logins and saved passwords went with the account, and nothing could read them again.
- **Mails about a request come only once**, and also for one that was canceled.
- **Soft Restart starts everything again.** Before, no mails were sent after it, sponsorships were not read, and the translator stopped working.
- **Soft Restart no longer leaves old threads behind.** Those that count visits and send mails went on, and with the old number of runners.
- **Every visit counts when a user opens the same page several times at once**, also for the popularity of a novel. Before, some were lost.
- **A wrong current password no longer signs you out**, and neither does a page about a user who was deleted.
- **Only administrators get the stack trace of a failed request** from the API, also when they open a chapter.
- **A server without mail says so** when somebody asks for a code or sends an invitation. Before, it reported a success.
- **A full library still takes a novel that is in it already**, and novels that were deleted make room again.
- **The library can be kept on MySQL or MariaDB**, with an address that starts with `mysql://` or `mariadb://`. Before, the driver was missing, requests failed, and a title or address could have 255 characters at most.
- **A database address with an escaped character works**, such as a password with `%40`.
- **A link to an unsupported site is taken with Allow Local Network on.** Before, it was refused where a VPN or DNS gives sites private addresses.
- **Opening the desktop app a second time says that the profile is open already**, and offers another one. Before, both worked on the same library, and the second one opened in your web browser.
- **The desktop app remembers the settings of the reader when it is closed and opened again at once.**
- **`lncrawl crawl` ends with an error code when there is nothing it can crawl**, such as for an unsupported site or a novel without chapters. Before, a script took that for a success.
- **A chapter that you untick in `lncrawl crawl` is not downloaded.**
- **`lncrawl config set` refuses what the settings page refuses**, such as 0 runners, and `lncrawl sources list -o` an unknown format.
- **A whole number in the settings file counts for a decimal setting**, such as `120` for `solve_timeout`. Before, the default was used.
- **One damaged file in `sources-local` no longer leaves the app without any source.** It is skipped, and named in the log.
- **A source can be saved or turned off while an update downloads.** Before, the page waited for it.
- **The status of a proxy is shown**, and one with a wrong port is refused. Before, such a port broke the Proxies page.
- **`SOLVER_URL`, `SOLVER_API_TOKEN` and `PROXY_URLS` are no longer copied into the settings file**, so changing them has an effect. What an older version copied stays until you empty the field.
- **Canceling a request stops it at once when its site has no source**, also while the app tries whether a known one reads it. A site that did not answer then is tried again later.
- **A site that asked the app to slow down gets its usual pace back later.** Before, a fast source stayed slow, one that has to be slow became too fast, and a source that was made slower had no effect on a site read before.
- **The tools of the source editor stop when you leave the page**, and the list of bases opens faster.

### Removed

- **Python crawlers are not loaded any more**, as announced in 4.15.0. This concerns only those you added yourself, in the `sources` folder of the data folder or by editing one on a server. The files stay where they are, but their sites need a [definition](https://github.com/lncrawl/sources) now. Novels downloaded with them stay in the library.
- **The language server for Python in the source editor is gone**, with its settings, the `lsp` extra and `/api/lsp`. The help for writing definitions stays.
- **`tier`, `md5`, `total_commits` and `contributors` are gone from the sources in the API**, and the last three from the page of a source. They say nothing about a definition.
- **The experimental `/browse` route is gone**, with its **Enable Browse** setting. It was off by default.

## [4.18.0] - 2026-12-31

### Added

- **Sponsors on GitHub get a tier on the server** for as long as the sponsorship lasts, once the new **Sponsorship** settings are filled in. A tier given by an administrator stays as it is.
- **Users can sign in with GitHub**, through the same settings. It does not create accounts.
- **Reaching a limit shows the tier that lifts it** where a sponsorship gives a tier, and **Make Artifact** lists every format, with the ones above the tier of the user marked.
- **Administrators have a Queue page.** It pauses the runners before a restart, and cancels, retries or deletes requests by user, source or type.
- **Administrators have a Storage page.** It shows what fills the disk, and deletes e-book files, images and the folders that deleted novels left behind.
- **Administrators have a Source Health page.** It lists the failures of each source, and can turn a source off for this server only. The page of a source shows everyone how well it works.
- **The Users page can be filtered by tier and by sponsorship.**
- **The source editor has more tools for writing and repairing a definition.** They show what each field found, try selectors and the search, find the base that reads a site, and check what stands between the server and the site.
- **Finished requests can be deleted**, and novels can be removed from the reading history.
- **Each volume on the novel page has a menu** to read, fetch or translate it, or to make its e-book.
- **A source that says it was asked too much is left alone for a while.** Its downloads wait, and go on by themselves after 5 minutes, or up to an hour if the site still refuses.
- **Guessing passwords is limited by address.** After 10 different wrong ones, the server takes no password from it for 15 minutes. A proxy in front of the server has to send `X-Forwarded-For`, or nothing is limited.
- **The desktop app says when a new version is out.** On Windows it also downloads the installer and opens it.

### Changed

- **The server no longer cleans up on its own.** An administrator starts the cleanup on the Storage page. The settings **Scrubber Cooldown** and **Disk Size Limit** are gone, so a server that relied on the limit has to be looked after there.
- **There are five tiers: Reader, Bookworm, Collector, Scholar and Sage.** Reader was Basic, Bookworm was Premium and Sage was VIP. Their limits are the same, but DOCX files now start at Collector.
- **The Docker image has no browser of its own any more**, and is about half as large. `compose.yml` starts a solver service beside it. If you run only the server container, start one as the README shows, or sites with a browser challenge fail.
- **Chrome on the computer where lncrawl runs comes before the solver service**, which is used where there is no Chrome or no screen.
- **Error messages are written anew.** They say what the site did, why the request ended and what could still help.
- **`lncrawl search` waits up to 40 seconds by default**, instead of 30, and sums up the sources that failed in one line. `lncrawl -ll search` lists them.
- **All pages of the web app share one look.**
- **The support dialog no longer opens by itself for the Bookworm tier and above.**
- **Updated** `lncrawl-scraper` to 1.22.1 and `lncrawl-sourcelib` to 0.6.7, or newer.

### Fixed

- **Every command starts faster**, by about five seconds on Windows with a PostgreSQL or MySQL database on `localhost`.
- **Searching the novels is several times faster on PostgreSQL.** The update adds the `pg_trgm` extension, so the database user must be allowed to create it.
- **The chapters of a volume open at once**, and deleting a big novel no longer takes minutes, also while the server is busy.
- **The server uses less memory.** The pictures of an EPUB are no longer loaded all at once, the Docker image gives memory back after a big job, and a client that sends its password with every request no longer takes a gigabyte.
- **A MySQL or MariaDB database works again**, and so does a SQLite database from an early 4.x version, which failed with `near ":param_1": syntax error`.
- **A chapter that was listed before its source was rewritten downloads again.** It failed with `{chapter.chapter_id} has no value in this context`.
- **The address of a chapter is told from that of its novel**, and the error says to use the latter.
- **A refused page is no longer reported as a fault in the app.**
- **Updating the sources no longer ends in `KeyError: 'hooks'`.**
- **A cover that could not be downloaded is asked for again.** The generated one stayed for good.
- **Testing a source works again.** Since 4.16.0 every test failed at `Novel Data`.
- **A new source written on Windows keeps the line endings of the others.**
- **The file name of an e-book has one space between words**, also for a title such as `Re: Zero`.
- **A user who is made an administrator can use the admin pages at once**, without a new login.
- **`lncrawl search` lists the titles closest to the query first.** A similar name on more sites could hide the one asked for.
- **A canceled request is shown as canceled**, not as failed, and a replay of it starts afresh.

## [4.17.1] - 2026-12-30

### Added

- **A request shows how far an e-book is while it is being made**, such as `pdf: Rendered 151 of 754 files`. It stood at 0% until the file was ready. For the formats made by Calibre through its API this needs `ebook-convert-api` 0.4.0 or newer.
- **The settings page has a search box.** It finds a setting in every panel by its name, its description or its key in `config.json`.

### Changed

- **The backend settings are easier to read.** The browser, proxy and scheduler settings have sections of their own instead of being among the crawler settings, related settings are next to each other, and names and descriptions are short. **Challenge Solver Service**, for example, is now **Solver Service** in the browser settings. Nothing you have set changes, and `lncrawl config` still has them under `crawler`.

### Fixed

- **A book that takes Calibre too long is no longer converted five times over.** Every timeout sent it again, so one long PDF kept the converter busy for up to 50 minutes and then failed. It fails once now, and says why.
- **The Disk Size Limit does not look through all files while the whole disk holds less than the limit.** Doing so after each start filled gigabytes of memory with file names.
- **The web app recovers by itself after the server restarts.** It could show "Something went wrong", also after a reload, when a proxy in front of the server answered for it meanwhile.

## [4.17.0] - 2026-12-30

### Added

- **The hidden browser ticks the "Verify you are human" box**, which sites show to visitors from a server, a VPN or a proxy. Chrome only. **Tick The Box Of A Challenge** in the crawler settings turns it off.
- **Sites that challenge every browser are asked once more under the name `lncrawl`**, because some let in a program that says what it is. **Crawler Name** in the crawler settings changes the name or turns this off.
- **A solver service can answer challenges**, for example for the Docker image, which has no Chrome. Set **Challenge Solver Service** in the crawler settings, or `SOLVER_URL`, to a [lncrawl-solver](https://github.com/lncrawl/solver) or anything with FlareSolverr's interface. `compose.yml` has one, started with `--profile solver`.
- **The Crawlers page shows which version of the sources is in use**, and when it was updated.

### Changed

- **The oldest request is finished first again**, as before 4.16.0.
- **Updating the sources takes seconds, not minutes**, also while crawls are running. The server no longer waits for it when it starts.
- **Sources now come only from [lncrawl/sources](https://github.com/lncrawl/sources)**, and the list of supported sites is at [lncrawl.github.io/sources](https://lncrawl.github.io/sources/). Python crawlers in the `sources` folder inside the installed app are not loaded any more. Those in the data folder still are.
- **`/health` no longer returns `users` and `jobs`**, because counting them for every healthcheck was slow.

### Fixed

- **Downloads no longer slow down when thousands of chapters are waiting**, and PostgreSQL no longer keeps a processor busy to pick the next job.
- **The pages of requests and jobs open faster on a big database**, and deleting old jobs is faster too.
- **The Disk Size Limit no longer reads through all files every half hour.** On a big library that took minutes and gigabytes of memory.
- **A picture that a site repeats in every chapter is kept only once**, on the disk and in the books.
- **A synopsis no longer shows pictures**, which were mostly adverts and empty boxes.
- **A request canceled just as it starts stays canceled.**
- **A source saved while the sources are updating is used at once.** The published one could stay in use until the next reload.
- **`is_done=false` lists the unfinished jobs** in the API. It returned the finished ones.

## [4.16.0] - 2026-12-28

### Security

- **The crawler only fetches addresses on the public internet**, so a novel URL can no longer read the server's own services. To crawl a site on your own network, turn on **Allow Crawling This Machine And Its Network** in the crawler settings.
- **Site icons need a login, and come only from the public internet.** Without an account, anyone could read addresses on the server's network through them (GHSA-h2f2-9ww2-g2rc). Icons kept by older versions are no longer served, and you can delete the `images` folder in the data folder.
- **Scripts in a chapter or a synopsis no longer run in the reader**, also in chapters downloaded before.
- **A novel can no longer put a file of the server into a book.**
- **A site login is each user's own**, saved under **Site Logins** and used only for that user's downloads. The ones saved before become the admin's. Chapters are still shared, so every user can read what a login downloads.
- **Your login is no longer in the address of covers, pictures and downloads**, nor in the links of an email. They carry a token that only opens files.
- **Logging out forgets the login on that device.** To use two accounts, pick **Add account** instead.
- **A link can no longer sign a visitor in to somebody else's account.**
- **A password reset link works once, and only resets the password.** It used to be a login to the whole account.
- **A new password signs out every other device.** When an admin sets it, the user signs in again everywhere.
- **The code that proves your email address can no longer be guessed.** It gets five tries, and at most five codes are mailed in an hour.
- **Signing in and asking for a reset link no longer tell whether an address has an account.**
- **Proposing a source no longer publishes your email address.** The commit carries your name only. Another user can no longer wipe your open proposal or replace its description.
- **A web page can no longer sign in to the desktop app** and run code on your machine. The app answers only its own window, whose login address now lasts ten minutes, not a year.
- **Pages of the app can no longer be shown inside another site, and load scripts only from the app itself.** The code editor no longer comes from a CDN.

### Added

- **Site Logins shows every site that can use a login.** Keep several for a site, choose the one to use, and test it without spending anything.
- **Sign in to a site in a browser window**, for uaa.com and wuxiaworld.com, instead of copying a cookie or a token. It works in the desktop app, or for an admin on the server's own computer, with **Browser Crawling** on.
- **A browser window opens for the check that you are a person.** Pass it, and your downloads are let in until the site asks again. It needs Chrome, with **Browser Crawling** on.
- **Downloads can finish without making an e-book.** Turn off **Auto Create Artifacts** in the crawler settings. **Make Artifact** still makes one.

### Changed

- **The desktop app opens its window at once**, and shows what it is doing while it starts. If it cannot start, the window says why and has a log to copy for a report.
- **JWT Signing Algorithm is no longer a setting.** It is always `HS256`. If you had set another one, everyone has to sign in again.
- **The key that signs logins is kept in the database.** The **JWT Token Secret** in your `config.json` is copied there at the first start, and has no effect after that.
- **Chrome answers browser challenges by default, and Firefox when there is no Chrome.** To keep Firefox, choose it under **Challenge Solver Browser** in the crawler settings. Chrome no longer needs the `websockets` package.
- **A request that fails on a browser challenge says why no browser was used.**
- **A chapter list that breaks off at a page the site refused is now an error**, not a novel with chapters missing.
- **`server-compose.yml` reads `TOR_POOL_ALLOWED_HOSTS` from `.env`.** To open the tor-pool dashboard under a domain name, list the name there.
- **Feedback is no longer kept in the app.** The **Feedback** link opens the issues page on GitHub, and a link to an old feedback opens its issue there. The `/api/feedback` routes are gone.
- **Passwords are hashed by `argon2-cffi` itself, and `passlib` is no longer installed.** Passwords stored before work as they did.
- **Updated** `lncrawl-scraper` to 1.16.0, `lncrawl-sourcelib` to 0.6.0 and `lncrawl-translator` to 0.4.2, or newer.

### Fixed

- **A failed job says why the site gave no chapter**, such as when the free chapters of the day are used up.
- **A search of all sources no longer holds up other requests.** Sites that need a browser are skipped and listed as failed.
- **A long request no longer keeps the ones after it waiting.** Open requests now share the runners.
- **Chapters translate again for a novel with a long synopsis or a very large glossary.**
- **The email about a finished e-book links to that e-book**, also for a translation or a single volume.
- **A Postgres or MySQL server from before March 2026 can be updated when it holds e-books.**
- **The web app works after an update of the server without a hard reload.** A browser that already shows "Could not load this page" recovers by itself.

## [4.15.3] - 2026-12-27

### Changed

- **Python 3.11.5 or newer is required** for an install with `pip`. The first fixed version of a library that reads the pages needs it. The Windows, macOS and Linux downloads and the Docker image bring their own Python.

### Fixed

- **A page can no longer keep the crawler busy for minutes** with a few kilobytes of nested elements (CVE-2026-126190).
- **The crawler list shows the latest sources first again.** The server never said when a source last changed, so every order by date came out alphabetical. The date now comes from the published sources, as a file on the server only tells when it was downloaded.
- **Updating the crawlers no longer stops the whole server.** Nothing else was answered until it had finished, for ten seconds or more.
- **Pressing Update twice no longer ends in an error.** The second press waits for the first one and shares its result, and a failed download says what went wrong.
- **Every mail that asks for an invitation gets its answer, and only one.** Some mail servers do not announce new mail, so the app now also looks for it every 30 seconds.

## [4.15.2] - 2026-12-26

### Changed

- **Guess Unsupported Sites first looks for a known site that works the same way**, such as the original of a mirror, and reads the new one like that, with its full chapter list. It guesses the page structure only when there is none. The first novel of a site takes up to a minute longer.
- **A search by title no longer adds everything it finds to the Novels page.** One search could add hundreds of novels nobody asked for. A result is added when somebody fetches it. To get the old behavior back, turn on **Fetch Novels Found By Search** in the crawler settings.
- **The left and right arrow keys change the chapter** when the reader scrolls. The other keys still move through the text, and with pages the arrows still turn them.

### Fixed

- **Refresh All on a library refreshes every novel in it**, not only the ones on the page that is shown.
- **One novel of a site that is turned off no longer stops a whole batch.** It is listed as failed with the reason, and the others are fetched.
- **Guess Unsupported Sites works on the web too.** A link to an unknown site was refused there, whatever the setting. An address inside the network of the server still is.
- **An e-book of one volume has only the pictures of that volume**, not every picture of the novel.
- **Each volume is a book of its own in reading apps.** Its e-book has the name of the volume in the title and its own id, where all of them used to look like the full novel.
- **Volumes and chapters are fetched and translated in the order they were asked for.** Fetch All Volumes could start with a later one.
- **The page of a request no longer breaks when the server sends an answer it cannot read**, such as while it restarts.

## [4.15.1] - 2026-12-26

### Added

- **An administrator can save a login for a site**, under Settings. It is stored encrypted and used whenever that site is crawled.
- **`lncrawl import <folder>` brings in the novels that version 3 saved on disk**, with their chapters, pictures and covers. It needs no network, and a novel that is already there only gets the text it is missing.
- **Administrators can edit the bases that many sites share**, from the crawler list. A change that would break a site that reads now is refused.
- **macOS has a disk image**, for Apple Silicon. Drag the app to Applications. It is not signed with an Apple developer account, so allow it the first time under **System Settings > Privacy & Security**.

### Changed

- **On Windows the app opens without a console**, and has its own button on the taskbar, which can be pinned. After an install with `pip`, the new `lncrawlw` program opens it the same way.
- **An invitation email also shows the token and the signup link.** Someone who writes in but already has an account is told how to log in or reset the password, and automatic mail is no longer answered.

### Fixed

- **A request is completed again when only some of its chapters or pictures failed.** In 4.15.0 one failure marked the whole request as failed, and sent the failure email. The count of failures is still shown.
- **A batch that fails or is canceled part way stops what is left under it**, and no longer makes the request above it look finished early.
- **The chapter picker in the terminal shows the right last chapter of a group**, on a long novel.
- **Crawlers you added yourself no longer fail** on a text replacement with a capital letter or a special character, or on extra data with numbers as keys.

## [4.15.0] - 2026-12-26

### Security

- **The language server of the source editor is only for administrators**, as the page already was.
- **Replaying a job is held to the limits of the user who replays it.**

### Added

- **Sites are now read from [declarative definitions](https://github.com/lncrawl/sources)**, downloaded and kept up to date automatically. They replace the Python crawlers this app used to carry.
- **Administrators can add and edit sources on their own server**, and a change is used right away. Pull requests go to `lncrawl/sources`, which the server's GitHub token needs write access to.
- **Novels show their status, other titles and translators**, where the site gives them. E-books carry them too.
- **Mark chapters read up to any chapter**, or unread from it on.

### Changed

- **180 Python crawlers are replaced by definitions**, which cover 201 sites and are updated without a release. Builds carry a copy, so a new install works offline. A crawler you added yourself still serves a site that has no definition, but this is the last version that loads Python crawlers.
- **The other 266 Python crawlers are gone because their sites closed or cannot be read.** Most were already turned off.
- **Python 3.11 or newer is required.**
- **Login tokens are handled by PyJWT** in place of `python-jose`, and other vulnerable dependencies are upgraded.
- **Browser fingerprints are current again**, at Firefox 160 and Chrome 154.
- **A site that needs a click opens its browser window after 45 seconds at most**, instead of two minutes, and the terminal says so.
- **Read chapters are stored as one row for each novel**, and carried over when the server starts. Back up a PostgreSQL or MySQL database first, as the old table is removed there.

### Fixed

- **A site behind a browser check no longer refuses every request after the check was passed**, and Firefox no longer opens on its Troubleshoot Mode box.
- **Being refused by GitHub no longer breaks the check for newer sources**, and sources stay available while they are updated.
- **The server starts again with `server-compose.yml`.** PostgreSQL is pinned to version 17. If `pgdata/PG_VERSION` says otherwise, set `POSTGRES_VERSION` to that number in `.env`. A browser can use tor-pool there too.
- **The server starts on a fresh install** with newer FastAPI releases.
- **Chapters no longer arrive shuffled, and a missing page is an error**, on sites that spread the chapter list over several pages.
- **An update of the app uses the crawlers it brings**, and the Windows installer clears out the previous version.
- **Three sources returned only part of a book**: `novelphoenix`, `tl.rulate.ru` and `lightnovelstranslations`.
- **Working again**: `novelfull.com`, `novelfull.net`, `wuxia.click`, `wtr-lab.com`, `novelbuddy.me`, `indowebnovel`, `tunovelaligera.com`, `kolnovel.com`, `wuxiaworld.site`, `novelrare.com`, `ifreedom.su`, `whatsawhizzerwebnovels.com`, `novgo.net` and `allnovelfull.com`.
- **Paid sites no longer fill a book with previews.** Only the free chapters are listed, or a locked chapter is reported as failed.
- **Refreshing a novel keeps what is already downloaded**, and text stays with its chapter when a site adds or removes one in the middle. Translations and reading history follow too.
- **Jobs that a restart interrupted are finished**, and a batch with a failed job is reported as failed.
- **The desktop app no longer empties a PostgreSQL or MySQL database it fails to upgrade.**
- **Comics download several times faster.**
- **An error a source explains is shown as it is**, such as a chapter that needs a membership.
- **PDF, MOBI, AZW3 and the other converted formats work with the converter of `server-compose.yml`**, and for a novel without an author.
- **An e-book is no longer cut short by a stray character in a title or a comment in a chapter.**
- **Text files keep a sentence on one line**, and words are no longer joined where a page wraps its lines.
- **Tables in a chapter keep their rows and cells**, and contractions keep their lower case in titles.
- **The page is no longer blank on some Windows installs**, where the registry lists `.js` files as plain text.
- **Chapters no longer turn unread on their own.** There is no limit for a user any more, and the whole server keeps the 2.5 million novels read last.
- **The reader tries again after a failed download**, and respects Auto Download for every tier.
- **Settings and commands**: an emptied number in the settings is refused, `lncrawl config set` understands `false`, `lncrawl sources list -o json` and `lncrawl config view -f json` print valid JSON, and `lncrawl crawl --noin` makes the formats that are available.
- **Smaller fixes**: Ukrainian novels keep their language, novels added together keep their order, a site without an icon shows the default one, a definition that turns search off is respected, a bracket in a title no longer breaks a job, a crawl no longer fails while it shuts down, the Docker image no longer collects dead browser processes, and administrators can add a source for a site that is turned off.

## [4.14.0] - 2026-08-03

### Added

- **51 new sources**, across English, Spanish, Chinese, Russian and Turkish. Most cost almost nothing to add: two new templates read any site built on WordPress categories or Blogger labels, which is what a large share of translation blogs are.
- **A link from an unsupported site can now be read by guessing the page structure** — off by default, via **Guess Unsupported Sites**. Chapter text comes out reliably; the chapter _list_ is inferred, so every result says how much of the list it could account for. Read that before trusting the download: a site that hides part of its list behind a button produces a book quietly missing chapters.
- **A Proxies screen, and proxies can now say what kind of address they are.** Only ISP, residential and mobile addresses get past a site that blocks on reputation, and every proxy used to be read as datacenter — so a residential proxy bought for exactly that was never used for it. Existing configuration imports automatically.
- **Six crawler settings you could not reach before**, including how many requests a site gets at once, and whether pages may be read from the Web Archive. Archive reading can recover a novel from a site that is gone for good; it is off by default because it sends the first visit to _every_ site to a snapshot.

### Changed

- **A rewritten HTTP layer, built around how sites detect crawlers.** Across 150 real source hosts it retrieves more of them, and a challenge is answered by a real browser whose clearance is then reused.
  - **Firefox solves by default, Chrome as the fallback**, with a **Challenge Solver Browser** setting to name one. Whichever browser solves decides what every later request has to look like, and Firefox reaches the most sites.
  - **The browser stays hidden, and shows itself only when hiding fails.** A hidden browser gets past every site a visible one does, so the window is worth opening only for the challenge nothing can answer alone — and once it is open it waits five minutes instead of ninety seconds, because somebody is there to finish it. A new **Challenge Solver Window** setting pins it to always hidden or always visible; on a server it stays hidden whatever you pick, since nobody could see it. Replaces the old headless switch.
  - **The Docker image ships Firefox on `arm64` as well**, so an `arm64` image can solve for the first time. **Set `TZ`** to the timezone your address looks like it is in: with the container clock left wrong it cleared one challenged site of six, and with it right, all six.
  - New `impersonate` setting; `selenium_grid` is gone.
- **50 source domains are flagged as rejected** — parked, redirecting into an ad network, or resold. None reported an error: a page full of adverts answers `200`, so the crawl succeeded and produced an empty book.
- **`wordexcerpt` and `webnovelonline` rebuilt** against the APIs their sites now use, after both became single-page apps their old selectors read as empty. `webnovelonline` now walks its whole listing — 1305 chapters where the page shows 50.
- **Forty sources were fetching fewer chapters at once than they could.** Ten go from one worker to three, thirty from two.
- **The README is rewritten and the site list moved to `SOURCES.md`**, so the front page is about installing and using the app rather than 600 lines of table.

### Fixed

- **An empty chapter is no longer saved and marked finished** — the most common way a source breaks, with no signal for it anywhere. It is retried now, and chapters already stored empty are reopened on their own. A challenge page served as `200` is no longer parsed as chapter content either.
- **A failed job says why, instead of showing a stack trace** — which defence is blocking, and whether any setting could help.
- **`allow_fallback_on_proxy_miss` said the opposite of what it does.** The direct address joins the proxy list ranked ahead of Tor and datacenter ones, so with a tor-pool configured at the default, requests were leaving from the machine's own address.
- **`lncrawl search` now ends when it says it will.** A 10 second timeout measured 74; the same search finishes in 16 and returns _more_.
- **The server no longer leaks memory on every failed request** — 66 MB per 800 requests, now flat over 6,400.
- Smaller: a page that never finished rendering is a diagnosis rather than a crash; a source's chosen HTML parser is finally used; a source's main address no longer varies between runs; what a crawl learned survives the command exiting; `chireads` search results have titles again.

## [4.13.1] - 2026-07-25

### Fixed

- **Translator Dashboard** — Fixes dependency import in PyInstaller build

## [4.13.0] - 2026-07-25

### Added

- **In-process translation engine** — the built-in translator backends (Google/Bing/Baidu/Microsoft/Lingva) are replaced by the external `lncrawl-translator` package run in-process, giving multi-engine routing and failover managed from an admin-gated dashboard mounted at `/api/translator`. New config: a `translator.enabled` master switch to turn the feature off, plus `translator.request_timeout` and `translator.config_file`
- **Novel glossary** — a per-novel, per-language translation glossary (new `add_novel_glossary_table` migration) is sent with every request and merged back from the engine so names stay consistent across chapters; manageable via the API and kept when a translation is deleted
- **Single-volume artifacts** — `POST /api/jobs/create/make-artifacts` accepts an optional `volume` (volume serial number) to build an e-book covering just that volume; artifacts record the volume in a new `volume` column (new `artifact_volume_column` migration) and can be filtered by it via `GET /api/artifacts`. Whole-novel listings (`list_latest`/novel page/download emails) still show only full-novel artifacts
- **Per-translation delete** — remove a single language's translation of a novel without touching the others (the glossary is preserved)
- **Translated titles & volume filtering** — `list_latest`/`get_latest` support a volume filter, and the chapter/volume detail endpoints accept a `language` query param to return translated titles
- **Library favorites** — favorite a library and list favorites (new `library_favorites` migration)
- **Reading history page** — new endpoints and response models surface reading stats and continue-reading
- **Basic-tier translation** — single-novel translation jobs are available to the basic tier
- **Automatic novel language** — a novel's language is detected and set while crawling

### Changed

- **Per-source request rate limiting** — `request_concurrency` and the rate knob are merged into a single per-source `request_rate_limit`, now enforced across every concurrent job hitting a source; `FetchService` uses one scraper instance per thread
- **Resilient desktop webview startup** — startup is reworked for a smoother experience: readiness is gated on `/health`, with a fail-fast path when the server exits early and a system-browser fallback
- **Faster CLI startup** — the FastAPI import is deferred off the crawler/source import path
- **Sliding sessions** — the current session is kept alive via a refresh token on `/me`, now with an absolute cap (new `server.session_max_lifetime`, default 30 days) and role/tier re-derived from the live user on each refresh
- **Translator dashboard proxying** — proxied via base-href injection instead of URL rewriting; only the translator API is admin-gated

### Fixed

- **SMTP** — reconnect stale connections before sending mail
- **Glossary merge race** — concurrent translation jobs of the same novel no longer collide on the glossary unique constraint or drop each other's terms
- **Invite reply loop** — the incoming Subject/Message-ID reused for threaded invite replies are sanitized, so a crafted email can no longer wedge the invite handler into an endless reprocess loop
- **Artifact listing count** — the paginated total now applies the same filters as the results, fixing page counts
- **Source crawlers** — migrated many sources to the declarative `request_rate_limit` attribute

## [4.12.0] - 2026-07-14

### Added

- **Novel list filtering** — `GET /api/novels` gains sort modes (`popular`, `updated`, `created`, `chapters`, `title_asc`, `title_desc`) via a new `NovelSort` enum, backed by a `novel_popularity` migration and activity-derived popularity scoring
- **Per-novel tags** — tag attachments now live in a dedicated `NovelTag` table (new `novel_tags` migration) instead of being embedded, with supporting DAO/service changes across `tags.py`, `novels.py`, and `crawler.py`
- **CLI resume & rate limit** (#3105) — `lncrawl crawl` gains `--resume`/`--missing` to download only not-yet-crawled chapters and `--rate-limit` to throttle requests; `--resume` and `--refresh` are mutually exclusive
- **`novelarrow.com`** — new source crawler

### Changed

- **Enums stored as plain scalars** — DAO models no longer use native DB enum types; enum columns are stored as plain scalars, removing the need for Postgres enum-sync migrations (new `drop_native_enums` migration)
- **Dialect-split schema evolution** — `services/db.py` schema evolution is now split by dialect, and the SQLite DB is rebuilt from the current models while preserving data
- **Sources list not cached** — `GET /api/sources` no longer caches its response

### Fixed

- **`novelfull`** — stop downloading duplicate "half" chapters, and drop an unnecessary `soup.decompose` call in chapter-body parsing
- **Source language generation** — corrected language derivation in the sources helper

## [4.11.0] - 2026-07-09

### Added

- **Continue reading** — a new history endpoint and supporting `HistoryService` logic surface the most recent in-progress chapter so readers can resume where they left off; new response models under `server/models/history.py`
- **Library covers** — a library now displays the first available novel cover as its cover image; `LibraryService` and the library DAO/response models updated accordingly
- **Daily active users** — `GlobalActivitySummary` gains a `dau` field alongside `mau`, and admin usage is aggregated by hour with day-of-week bucketing

### Changed

- **Recommendation service** — improved recommendation logic and wiring across `recommendations.py`, `novels.py`, and `crawler.py`
- **Job dependency handling** — `FETCH_LATEST` jobs now respect dependencies; pending-job retrieval refactored (dropped the `skip_domains` parameter)
- **Activity retention** — `Scrubber` deletes `UserActivity` records older than 90 days

### Fixed

- **`lightnovelstranslations.com`** (#3067) — stop prepending the scraper origin to an already-absolute novel URL, which produced a malformed 404ing URL
- **Chapter history** — corrected chapter history addition
- **SQLAlchemy 2.0** — fixed usage list compatibility

## [4.10.0] - 2026-06-28

### Added

- **Activity heatmap** — hourly usage heatmap bucketing events by day-of-week × hour-of-day using portable integer epoch math (identical on SQLite and PostgreSQL) and shifted by a `tz_offset` query param to reflect the viewer's local time, plus additional activity-dashboard metrics — useful for spotting low-traffic deploy/maintenance windows
- **One runner per domain** — the job scheduler now guarantees a single runner processes a given domain at a time; new `job_domain` migration with supporting DAO/service logic
- **GitHub feedback** — feedback is submitted directly as GitHub issues via `utils/github.py`; the local `feedback` table is dropped (new migration)

### Changed

- **DB schema validation reworked** — schema validation now runs through `services/db.py` on startup, with a dev `migrate` command and a lint-workflow hook
- **Job runner hardening** — added a drain loop and failure safety net, consolidated queue claims, only cancels stuck jobs on runner reset, rests between iterations, and runs `gc` during scheduler reset
- **`openai` moved to a dev dependency**; CI workflows optimized
- **Updated `lncrawl-scraper`**

### Fixed

- **`freewebnovel`** (#3060) — source corrected
- Assorted cleanup and minor fixes across the crawler, binder, mail, and static-file middleware

## [4.9.0] - 2026-06-20

### Added

- **IMAP inbox listener** — `MailService` gains a start/close lifecycle and an IMAP IDLE loop (via `imap-tools`, defaults to ProtonMail Bridge on `localhost:1143`). Incoming mail from an unregistered sender automatically triggers an invite through the admin referral flow; known users are left untouched. Gated behind a new `imap_enabled` config flag (off by default); outbound mail is likewise gated behind `smtp_enabled`
- **Fetch-missing / fetch-latest jobs** — two new `JobType` values, `FETCH_MISSING` (60) and `FETCH_LATEST` (61), with dedicated handlers and `POST /api/job/create/fetch-missing` / `fetch-latest` endpoints for filling chapter gaps and pulling newly released chapters. New `sync_jobtype` Alembic migration for PostgreSQL compatibility
- **Admin activity dashboard** — `GET /api/admin/activity?type=<kind>&days=<n>` backed by four focused service methods (summary, daily active users, per-type trend, top users); new response models in `server/models/activity.py`
- **Artifact download tracking** — new `ActivityType.ARTIFACT` (12) recorded when a file under `/artifacts/` is served; other static downloads remain `DOWNLOAD`
- **Browser navigation middleware** — a `/browse/*` proxy (`BrowserNavigation`) fetches remote URLs through the scraper engine and rewrites links so navigation stays within the local server, injecting a JS interceptor that routes `fetch`/XHR/anchor clicks through the same prefix. Adds a `browse_helper` utility and an `assets/scripts` package
- **Proxy toggle** — new config option to enable/disable proxy usage in the crawler

### Changed

- **Multiple proxies supported** — proxy config reworked to accept a list of proxies; `lncrawl-scraper` bumped accordingly
- **Activity worker count** — user-activity tracking now uses `runner_concurrency` as the worker count

### Fixed

- **Active-user count** — `get_admin_summary` counted activity types instead of distinct users; replaced with a `COUNT(DISTINCT user_id)` subquery, fixing PostgreSQL compatibility
- **Sources** — updated `aquareader.net` (#3035) and `lightnovelpub.org`; regenerated source index

## [4.8.0] - 2026-06-13

### Added

- **Job notifications** — `JobNotificationService` dispatches email on job state changes (pending → running → success/failure) via a background `TaskManager`; triggered from handler helpers (`_set_running`, `_set_success`, etc.)
- **Docker healthcheck** — server container now exposes a `/health` probe

### Changed

- **Job runner refactored into typed handlers** — `JobRunner` now dispatches via a `_HANDLER_REGISTRY` of `BaseHandler`/`BatchHandler` subclasses; each job type has its own module under `scheduler/handlers/`
- **Web app synced before Docker build** — `lncrawl-web` artifacts are pulled in as part of the Docker build step
- **`crawler_version` stamped on novel/chapter updates** — upserts now use a merge strategy to preserve existing data

### Fixed

- **Server hangup** — root cause of hang addressed (event lock contention / crawler resource leak)
- **Server crash** — crawler resource leak on shutdown fixed; Docker healthcheck added
- **`crawl.py`** (#3030) — regression in CLI crawl flow corrected
- **Torproxy** — re-enabled after an unintended regression

## [4.7.0] - 2026-06-12

### Added

- **Background search jobs** — novel search is now a proper background job with two new `JobType` values:
  - `SEARCH_SOURCE` — searches a single crawlable source; trigger via `POST /api/job/create/search-sources?domain=…`
  - `SEARCH_ALL_SOURCES` — fans out across every searchable source, spawning one `SEARCH_SOURCE` child per source; idempotent on retry
  - `JobRunner` handles execution: results stored in `job.extra`, matched URLs create a `NOVEL_BATCH` child job
  - New Alembic migration (`add_jobtype`) for PostgreSQL compatibility
- **PAUSED job status** — new `JobStatus.PAUSED` enum value for finer job lifecycle control
- **Per-tier search-job rate limiting** — `BASIC` users are capped at 1 concurrent search while the general active-job quota remains independent; search query length validated (2–50 chars); results sorted by match ratio
- **NovelFire search** — `SEARCH` capability added to `NovelFireCrawler` (#3009)

### Changed

- **Removed vendored `lncrawl/cloudscraper`** — the embedded Cloudflare-bypass fork (v1/v2/v3 handlers, captcha integrations, JS interpreters, 7 913-line `browsers.json`) has been removed; HTTP scraping is now delegated to the [`lncrawl-scraper`](https://github.com/dipu-bd/lncrawl-scraper) package
- **JavaScript engine replaced**: PyExecJs → quickjs → **exejs** — lighter dependency, no Node.js or external runtime required
- **Proxy support in scraper** — the `lncrawl-scraper` integration now supports proxies; `build-essentials` added to Docker base image (#3014)
- **BrowserTemplate merged into SoupTemplate** — `BrowserTemplate` is integrated directly into the soup template hierarchy rather than being a standalone class; all browser-based sources refactored accordingly
- **Job service hardening** — event locking and improved update logic in `JobService`; request timeouts in the scraper adjusted
- **Docker improvements** — faster image builds; updated `compose.yml` and server-compose files; fixed unintended root access in `server-compose`
- **truyenfull**: updated domain and search URL; `base_url` changed to a list to support multiple domains (#3010)

### Fixed

- **Security** — path-traversal / static-file exposure vulnerability fixed in `app.py` and `staticfiles.py` (#3005)
- **katreadingcafe** — chapter link validation logic corrected to filter out non-chapter URLs (#3026)
- **Race condition** — parallel search result aggregation could yield inconsistent data under concurrent writes; fixed with proper locking
- **EPUB + NovelFire** (#2993):
  - Duplicate chapter title and serial number removed from chapter body content
  - `download_chapter_body` header extraction improved (regex + text normalisation)
  - EPUB serial heading logic refactored
- **Source loading on restart** — a failure loading one source no longer aborts the full reload cycle
- **Cover download** — full error stack trace suppressed for non-critical cover fetch failures
- **PyInstaller packaging** (`setup_pyi`) — fixed a regression in frozen-binary builds

## [4.6.0] - 2026-05-29

### New Features

- **Novel Recommendations** — the server now suggests related novels based on what you're reading
- **Machine Translation** — full translation service with multiple backends (Bing, Google, Lingva, Baidu) with automatic failover; translates chapter content, chapter titles, and artifacts (EPUB/etc.)
- **Granular translation job types** — translation tasks are now split per-resource (chapter, volume, title) instead of one monolithic `TRANSLATION` job, giving finer progress tracking
- **Referral / invite system** — users can invite others via email with a referral link
- **Expanded browser detection** — Brave, Vivaldi, Yandex, and Whale are now recognized for app-mode launching alongside Chrome/Edge
- **More supported translation languages**

### Improvements

- Browser automation migrated from Selenium to **nodriver** for more reliable JS-rendered site scraping
- Switched to a **custom caching layer** instead of `cachetools` for better control
- Announcement banners improved in the web UI
- Chapter body cleaning improved when downloading
- User activity tracking added (page visits, static file downloads)
- Webview fallback now shows just the terminal when no app-mode browser is found
- Tightened API access control; auth guards now use `Security()` instead of `Depends()`
- Removed initial content when a language is pre-defined
- Invitation email subject line updated

### Bug Fixes

- Fixed SQLite compatibility issue with migrations (`batch_alter_table`)
- Fixed Calibre-based artifact generation when using translations
- Fixed searching regression
- Fixed chapter fetch/translate functions not passing user ID correctly
- Fixed `select_descendants` typo in security module (#2966)
- Fixed invalid URL exceptions crashing `fetch_chapter` and `fetch_image`
- Fixed `ensure_load` crashing when sync thread was already cleaned up
- Fixed app startup issues

### Source Updates

- **wtr-lab.com** — multiple fixes and updates
- **novelfire.py** — several iterative fixes
- Chapter title tag removal extended to `<h4>` elements
- More sources flagged as rejected/inactive in the index

### Internal / Infrastructure

- `lncrawl-web` is no longer a git submodule; web build artifacts are bundled directly
- Removed deprecated `fetch-novel` API endpoint (replaced by `fetch-novels`)
- Python 3.15 excluded from psycopg test matrix (not yet supported upstream)
- `server-compose.yml` updated

**Full diff:** https://github.com/dipu-bd/lightnovel-crawler/compare/v4.5.0...v4.6.0

## [4.5.0] - 2026-05-20

### Bug Fixes

- Fix crash when downloading novels with more than 9 volumes ([#2970](https://github.com/lncrawl/lightnovel-crawler/issues/2970))
- Fix artifact download failing with `400 Bad Request` when filename contains `%` ([#2963](https://github.com/lncrawl/lightnovel-crawler/issues/2963))
- Fix PostgreSQL database connection broken since v4.2.1 ([#2981](https://github.com/lncrawl/lightnovel-crawler/issues/2981))
- Fix storage path directory not being created before writing URL in `_build_url`
- Add MIME type handling for file responses in the web server
- Fix browser detection on Flatpak environments

### New Features

- **Windows installer**: Added Inno Setup-based installer (`lncrawl.exe`) for proper install/uninstall on Windows
- **Fallback browser window**: When Chrome/Edge is not found, a tkinter window with the app icon is used as fallback
- **Faster Windows startup**: Switched to `--onedir` mode on Windows (vs `--onefile` on Mac/Linux) for quicker launch
- Added explicit `app` subcommand to CLI for launching the webview directly
- Improved URL building in webview server

### New Sources

- Added [novelfrance.fr](https://novelfrance.fr) ([#2946](https://github.com/lncrawl/lightnovel-crawler/pull/2946))

### Updated Sources

- Updated [wattpad.com](https://wattpad.com) ([#2983](https://github.com/lncrawl/lightnovel-crawler/pull/2983))

### Internal Changes

- Refactored LSP session management and source synchronization logic
- Enhanced LSP configuration and logging; updated dependencies
- Fixed `ruff` format command syntax in lint workflow

## [4.4.0] - 2026-05-16

### New Features

- **LSP server**: Implemented a built-in Python Language Server (`pylsp`) for source code editing, with improved readiness checks and restart logic
- **Source management API**: Added API endpoints for source code retrieval, management, and live testing directly from the web UI
- **GitHub integration**: Added GitHub token management and enhanced `GitHubClient` for fetching/editing remote source files; added remote edit link per source
- **Source testing for admins**: Admin role check and expanded source testing functionality; non-admins receive a proper error when attempting to run modified source code
- **Domain endpoint**: New endpoint to retrieve a source item by domain; `extract_host` utility for reliable domain extraction in novel creation
- **`PageSoup.prettify`**: Added `prettify` method to `PageSoup` for cleaner debug output in crawler tests
- **`dev` Makefile target**: New `make dev` target added; `watch` dependency updated
- **Pyright type checking**: Added Pyright static analysis to the lint CI workflow

### Bug Fixes

- Fixed app launch inside the webview (#2942 — also fixes webview not starting on Windows, and UV path in Makefile on Windows)
- Fixed empty chapter bodies produced by the NovelFull template
- Fixed `novelbin` and related NovelFull-based sources
- Fixed chapter list and chapter body parsing in the `novelight` source
- Fixed executor initialization in `CentralNovelCrawler`
- Fixed port extraction in `extract_host` when the port value is `None`

### Improvements

- **Faster startup**: Refactored initialization path to make CLI/server startup significantly faster
- **Chapter sync**: `ChapterService.sync` now preserves `is_done` flag and merges `extras` rather than overwriting
- **BrowserTemplate**: Fallback browser now runs in headless mode
- **TaskManager**: Refactored to manage progress bars internally; removed unused proxy module
- **EPUB metadata**: Corrected group position handling in EPUB metadata (#2905)
- **TextCleaner / Webfic**: Enhanced text cleaning and Webfic source processing
- **Crawler versioning**: Updated versioning logic; `process_info` now captures commit time
- **PR models**: Refactored PR creation models, added PR fetch endpoint, improved error handling and formatting
- **Type hints**: Improved type hint consistency across models, config, `json_tools`, and scripts
- **User index**: Optimized user index file handling
- **History limit**: Added configurable history limit to project setup

### Source Updates

- `royalroad.com` — updated (×2)
- `novelcool.com` — updated (×2)
- `freewebnovel` — updated
- `asianovel.net` — updated

### Dependency Updates

- `pyease-grpc` → `1.8.0`
- `mako` → `1.3.12` (#2950)
- Added `urllib3` version constraint
- Updated Dockerfile to sync all extras and groups during build
- Updated license metadata in `pyproject.toml`

## [4.3.1] - 2026-05-06

- Updated the version from 4.3.0 to 4.3.1.
- Modified the WebView initialization to persist cookies and storage under the APP_DIR, improving user experience and data management.

## [4.3.0] - 2026-05-06

- Refactor core components and enhance crawling functionality by @dipu-bd in https://github.com/lncrawl/lightnovel-crawler/pull/2910
- Bump mako from 1.3.10 to 1.3.11 by @dependabot[bot] in https://github.com/lncrawl/lightnovel-crawler/pull/2927
- Bump cryptography from 46.0.6 to 46.0.7 by @dependabot[bot] in https://github.com/lncrawl/lightnovel-crawler/pull/2918
- fix: fenrirealm.com crawler broken after site migration to SvelteKit by @pathsny in https://github.com/lncrawl/lightnovel-crawler/pull/2928
- fix: update skydemonorder crawler for Livewire migration by @josegonzalez in https://github.com/lncrawl/lightnovel-crawler/pull/2935
- Bump lxml from 6.0.2 to 6.1.0 by @dependabot[bot] in https://github.com/lncrawl/lightnovel-crawler/pull/2931
- Update server configuration and improve database handling
  - Changed the default server port from 8080 to 8181 in the Docker Compose configuration and server command.
  - Enhanced the database connection handling by using `engine.begin()` for transactions.
  - Updated the database schema verification method to improve clarity and logging.
  - Refactored EPUB generation logic to ensure proper item addition to the book structure.
  - Adjusted the HTML parsing logic in the Freewebnovel template for better selector usage.

## [4.2.1] - 2026-04-04

- Bump pygments from 2.19.2 to 2.20.0 by @dependabot[bot] in https://github.com/lncrawl/lightnovel-crawler/pull/2906

## [4.0.0] - 2026-03-26

### Highlights

- **Desktop:** Running `lncrawl` with no subcommand starts the **GUI (webview)** and local server by default.
- **Libraries:** Library management: create, edit, search, and browse libraries with improved UI and API support.
- **Accounts & security:** User model and verification flow simplified; **API tokens** for automation; stricter user listing and inactive-user handling.
- **Jobs & downloads:** Artifact **file sizes** tracked; job cleanup and **feedback** tooling; **content-disposition** fixes for downloads.
- **Crawling:** **Login** support on the crawl command; **list sources** output format options; site availability checks; **cloudscraper** integration refactored and updated to track upstream via a **git dependency**.
- **Sources:** Many sources updated, new indexes, and fixes across languages and templates.

### Packaging & platform

- **Python:** Project and CI target newer Python (3.12+; tooling also tracks 3.14 where applicable).
- **Dependencies:** **`uv`** is the supported way to install and sync the project (`uv.lock`).
- **Docker & CI:** Smaller images, workflow updates (e.g. Astral **uv** setup), improved release and PyPI publish flows; **PyInstaller** builds refined (including Windows **no-console** option).
- **License:** **GPLv3** (see repository license and terms/privacy docs where applicable).

### Breaking or notable changes

- **License** changed from MIT to **GPLv3** — review if you redistribute or embed the app.
- **CLI default:** No subcommand no longer “does nothing”; it **opens the GUI** — use explicit subcommands (`crawl`, `server`, `config`, etc.) for scripting.
- **Tooling:** Expect **`uv`** and updated **Makefile**/`pyproject` workflows instead of legacy `pip install -r requirements.txt` flows.
- **Scraper:** Built-in **proxy management** was removed; adjust any custom proxy setup accordingly.

### For contributors

- Linting uses **black**, **isort**, and **flake8**; `make lint` and CI align with the new layout.
- **Alembic** migrations and **artifact** schema changes (e.g. file size column) — run migrations when upgrading existing databases.

## [3.10.1] - 2025-06-16

- fix: allow downloads of all free chapters by @josegonzalez in https://github.com/dipu-bd/lightnovel-crawler/pull/2667

## [3.9.3] - 2025-06-01

- Version 3.9.3 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2653

## [3.9.0] - 2025-05-31

- Fixes Search #2649
- Version 3.9.0 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2651

## [3.8.1] - 2025-05-30

- Added source fenrirscan by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2633
- Remade Meionovel by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2635
- added source arcane translation by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2636
- added source novel543 by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2637
- rework 69shuba by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2639
- added source ranobenovel by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2643
- update source xbanxia by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2644
- added source fenrirealm by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2640
- Adds pandanovelco by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2645
- Added tags and summary to templates + new source novlov by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2638

## [3.8.0] - 2025-05-18

- Use existing template for Fenrir Translations by @kardigun in https://github.com/dipu-bd/lightnovel-crawler/pull/2545
- Fix wtr for non AI translated novels by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2565
- Dev by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2566
- Fix webnovel.com source in https://github.com/dipu-bd/lightnovel-crawler/pull/2572
- Ceunovel is down by @Magos-Technicus in https://github.com/dipu-bd/lightnovel-crawler/pull/2582
- Fix NovelNext by @redowan99 in https://github.com/dipu-bd/lightnovel-crawler/pull/2595
- Fix fanmtl.com / resolve_future add exceptions by @miguelmazetto in https://github.com/dipu-bd/lightnovel-crawler/pull/2601
- fix(novelfull): remove embedded ads from chapter content by @frenicohansen in https://github.com/dipu-bd/lightnovel-crawler/pull/2609
- fix(reaperscans): update crawler by @frenicohansen in https://github.com/dipu-bd/lightnovel-crawler/pull/2612
- Add powanjuan source by @shinyPy in https://github.com/dipu-bd/lightnovel-crawler/pull/2615
- Update requests requirement from <2.30.0,>=2.20.0 to >=2.20.0,<2.33.0 by @dependabot in https://github.com/dipu-bd/lightnovel-crawler/pull/2625
- Add KatReadingCafe source. by @shinyPy in https://github.com/dipu-bd/lightnovel-crawler/pull/2626
- This updates termux by @FunMan1995 in https://github.com/dipu-bd/lightnovel-crawler/pull/2627
- Fixed Wtrlab Chapter Body by @redowan99 in https://github.com/dipu-bd/lightnovel-crawler/pull/2624
- Adding Literotica & Adding LeafStudio by @redowan99 in https://github.com/dipu-bd/lightnovel-crawler/pull/2623
- refactor: use tenacity for request retries by @frenicohansen in https://github.com/dipu-bd/lightnovel-crawler/pull/2610

## [3.7.5] - 2025-01-11

- Update mtlnovel.py by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2530
- Fixed royal road watermark issue. #2531 by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2532
- Source-Issue template change by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2536
- Fix source syosetu by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2533
- Revert "Fixed royal road watermark issue. #2531" by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2537
- Fixed royal road watermark issue by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2538
- Dev by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2539
- Fix novelight.net by @kardigun in https://github.com/dipu-bd/lightnovel-crawler/pull/2535
- Add Fenrir Translations source by @kardigun in https://github.com/dipu-bd/lightnovel-crawler/pull/2540
- Add raeitranslations.com source by @kardigun in https://github.com/dipu-bd/lightnovel-crawler/pull/2542
- Add asianovel.net and wuxiasky.net sources by @kardigun in https://github.com/dipu-bd/lightnovel-crawler/pull/2541
- Dev by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2547

## [3.7.4] - 2024-12-24

- Inverse invalid check by @AntonOfTheWoods in https://github.com/dipu-bd/lightnovel-crawler/pull/2410
- Add alt source for 69shuba by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2415
- Comment Removal by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2417
- add ebotnovel.com by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2419
- add ckandawrites.online by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2420
- add xnunu.com by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2421
- fix faqwiki not supporting www subdomain by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2424
- Add source 27k/乐阅读 by @Zokhoi in https://github.com/dipu-bd/lightnovel-crawler/pull/2437
- Fix search for 69shuba.cx by @Zokhoi in https://github.com/dipu-bd/lightnovel-crawler/pull/2438
- Correct condition when cover file does not exist by @Gilfaro in https://github.com/dipu-bd/lightnovel-crawler/pull/2448
- Add new domain name for 69shuba by @Zokhoi in https://github.com/dipu-bd/lightnovel-crawler/pull/2456
- Update ddxs domain name and bad text by @Zokhoi in https://github.com/dipu-bd/lightnovel-crawler/pull/2457
- Add searching for piaotian by @Zokhoi in https://github.com/dipu-bd/lightnovel-crawler/pull/2455
- Added new sources by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2480
- Fixes source teanovel.com by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2478
- Dev by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2485
- Generate source index by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2486
- Update VERSION by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2495
- Fix wordrain by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2496
- added novelmtl source wuxiabox.com by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2501
- added source mydramanovel.com by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2502
- Update centralnovel.py by @Magos-Technicus in https://github.com/dipu-bd/lightnovel-crawler/pull/2516
- Add wtrlab source by @divyam-gawde in https://github.com/dipu-bd/lightnovel-crawler/pull/2518
- Create novelLight by @Ankush12345567 in https://github.com/dipu-bd/lightnovel-crawler/pull/2521

## [3.7.2] - 2024-07-07

- Add source by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2388
- genesistls.com: add source crawler by @Alazari-main in https://github.com/dipu-bd/lightnovel-crawler/pull/2396
- Add source by @CxRxExO in https://github.com/dipu-bd/lightnovel-crawler/pull/2397
- Add source piaotian / 飘天文学网 by @Zokhoi in https://github.com/dipu-bd/lightnovel-crawler/pull/2393
- Rate limit 69 shuba by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2403
- Fix navigation. by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2409

## [3.7.1] - 2024-05-11

- Fix novel search on empty titles by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2372

## [3.7.0] - 2024-05-11

- Add continuous navigation when arrow key is held down by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2353
- fix chinese source ddxsss by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2367
- Sort search results by amount then by similarity with input by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2364
- Version 3.7.0 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2371

## [3.6.0] - 2024-04-30

- Bug fix by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2325
- Update wtrlab.py by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2346
- Fix image fetching by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2351
- Add source by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2352
- fix chapter detection by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2360
- Version 3.6.0 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2362

## [3.5.1] - 2024-04-04

- Added url to readlightnovelorg.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2286
- add new crawler for ddxsss by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2287
- cleaner: keep HTML table structure more intact by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2292
- Core adjustments (typing, misc fixes, replacing os.path with pathlib.Path) by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2293
- URL change by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2289
- Added new sources by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2311
- Create webtoon.py by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2320
- Arabic fix by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2321
- source by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/2322

## [3.5.0] - 2024-02-25

- new domain for 69shuba by @nd2024 in https://github.com/dipu-bd/lightnovel-crawler/pull/2227
- Fix source by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2230
- add tigertranslations.py as new english source by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2232
- update lightnovelreader.py URL for readlightnovel.app to readlitenove… by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2237
- add faqwiki.py as english source by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2238
- add webfic multilingual source by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2239
- fixed isotls by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/2250
- Update royalroad.py by @needKVAS in https://github.com/dipu-bd/lightnovel-crawler/pull/2251
- Fix tw.m.ixdzs.com & www.aixdzs.com by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2253
- cleanup and fix 69shuba / 69shu / 69xinshu by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2256
- bato: fix empty chapters by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2257
- add new source: luminarynovels by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2258
- Fix mangabuddy chapter downloading by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2259
- QoL: Miscellanous Fixes by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2266
- Fix Syosetu and Fanstrans by @NilanEkanayake in https://github.com/dipu-bd/lightnovel-crawler/pull/2243
- add wtrlab multilingual source by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2245
- add Uukanshu (www & tw subdomains) by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2264
- add nyxtranslation as a new en source by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2268
- fix: reaperscans by @kuwoyuki in https://github.com/dipu-bd/lightnovel-crawler/pull/2277
- Add NovelDeGlace by @Vuizur in https://github.com/dipu-bd/lightnovel-crawler/pull/2278
- freewebnovel add new mirror & remove self-promo by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2281
- fix uukanshu possible failure on synopsis by @camp00000 in https://github.com/dipu-bd/lightnovel-crawler/pull/2279

## [3.4.2] - 2024-02-18

- Fix #2200 by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2203
- Added new mirror for FreeWebNovel by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2207
- Fix Calibre on macOS by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2202
- Add libxcb-cursor0 to Dockerfile by @rdonaldwilson in https://github.com/dipu-bd/lightnovel-crawler/pull/2208
- Fix wuxiaworld.com by @alzamer2 in https://github.com/dipu-bd/lightnovel-crawler/pull/2204
- Change in Termux installation manual by @pmosko in https://github.com/dipu-bd/lightnovel-crawler/pull/2248

## [3.4.0] - 2023-11-14

- Memory optimization by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2193
- A better version of PR #2155. by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2196
- support single chapter volumes by @HeliosLHC in https://github.com/dipu-bd/lightnovel-crawler/pull/2051
- Fix Source by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2198

## [3.3.2] - 2023-11-01

- new domain for allnovelfull and Added New Source (daotranslate.com) by @neoryd in https://github.com/dipu-bd/lightnovel-crawler/pull/2171
- Fix source by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2173
- Fix sources and Added new sources by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2176
- Fix cannot identify image file <\_io.BytesIO by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2186
- Fix license badge on ReadMe showing Apache 2.0 when actual license is GPLv3. by @Dimi1010 in https://github.com/dipu-bd/lightnovel-crawler/pull/2184
- Version 3.3.2 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2187

## [3.3.1] - 2023-10-17

- Create rulate.py by @needKVAS in https://github.com/dipu-bd/lightnovel-crawler/pull/2086
- Update README.md by @needKVAS in https://github.com/dipu-bd/lightnovel-crawler/pull/2090
- added synopsis and tag by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2088
- Added synopsis and tags by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2087
- Update Telegram bot to python-telegram-bot 20.5 by @pmosko in https://github.com/dipu-bd/lightnovel-crawler/pull/2092
- fix: removed wuxiaclick by @wuxmes in https://github.com/dipu-bd/lightnovel-crawler/pull/2085
- Syosetu volume error fix by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2083
- Added synopsis and fixed author by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2141
- fix author by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2145
- novel-bin.net by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/2139
- Fix source by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2147
- Update novelgate url by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2158
- Fix PDF exporting with docker by @rdonaldwilson in https://github.com/dipu-bd/lightnovel-crawler/pull/2150
- Fix jaomix.py -> error No chapters found by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2148
- Fixed "No chapters found" error in two sources by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2161
- New option and source by @CryZFix in https://github.com/dipu-bd/lightnovel-crawler/pull/2167
- Version 3.3.1 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2168

## [3.3.0] - 2023-09-08

- Dropped support for python 3.7
- Fix chrysanthemumgarden by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2066
- Fixed Freewebnovel by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/2068
- Update novelsemperor.py by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2070
- 1stkissnovel fix by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2080
- Headers not passing to get_soup fixed. by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2079
- Updated the source URL for the Chinese content from '69shu' to '69shuba' by @Aeterno8 in https://github.com/dipu-bd/lightnovel-crawler/pull/2075
- Fix for Calibre PDF generation. by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2081
- Version 3.3.0 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2084

## [3.2.10] - 2023-08-27

- Fix ranobes, switch to browser on bot detection by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/2050
- Create ranobelib.py by @needKVAS in https://github.com/dipu-bd/lightnovel-crawler/pull/2044
- Update chrysanthemumgarden.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2042
- source file by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/2060
- Fix to work on Chrome116 with undetected-chromedriver 3.5.3 by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/2054
- Ratelimiting in taskmanager by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/2053
- Use chardet by default to find the encoding by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2040
- Add source Xbanxia. by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2061
- Fixing Novelgate source. by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2062

## [3.2.9] - 2023-08-18

- HOTFIX for scribblehub browser search blocking search progess by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/2013
- Hottfix: scribblehub by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2016
- Move Docker image from 11 to 12 (Bullseye to Bookworm) by @maroney-tm in https://github.com/dipu-bd/lightnovel-crawler/pull/2018
- Create 69shu.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2022
- new url lightnovelreader.app by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2024
- Create wuxiaclick.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2026
- Create engnovel.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/2028
- Solve source 1stkissnovel.org issue by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2032
- fixed source by @ismaelcompsci in https://github.com/dipu-bd/lightnovel-crawler/pull/2034
- Fix undetected_chromedriver version issue #2035 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2036
- Fixed infinitetrans source by @zGadli in https://github.com/dipu-bd/lightnovel-crawler/pull/2043
- Version 3.2.9 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2037
- Update freewebnovel.py by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2047

## [3.2.8] - 2023-07-21

- fix: calibre binder by @kuwoyuki in https://github.com/dipu-bd/lightnovel-crawler/pull/2003
- Rewrite for lightnovels.me by @Seven0492 in https://github.com/dipu-bd/lightnovel-crawler/pull/1993
- Update mixednovel.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1997
- Update readwn.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1996
- new url by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/2000
- lightnovelheaven synopsis and tag support by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1998
- Feature novelhallcom rewrite by @Seven0492 in https://github.com/dipu-bd/lightnovel-crawler/pull/1999
- Some options seems deprecated in selenium by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1991
- Fixed typo in ReadWNCrawler by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/2007
- Rewrite scribblehub.com with browser by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1992
- Rewrite for ranobes.top using browser by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1990
- Fix NovelMTLTemplate for single page chapter list by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/2006
- Version 3.2.8 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/2012

## [3.2.7] - 2023-07-01

- Fix for bestlightnovel and a new source anime-sama.fr by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1945
- Fix indowebnovel info and list chapters by @yogasw in https://github.com/dipu-bd/lightnovel-crawler/pull/1949
- Update sources by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1950
- Add source skydemonorder by @ismaelcompsci in https://github.com/dipu-bd/lightnovel-crawler/pull/1959
- add novelku.id by @yogasw in https://github.com/dipu-bd/lightnovel-crawler/pull/1967
- Update sources by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1968
- Fix typo by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1977
- Update 1stkissnovel.py domain has changed from .love to ,org by @Anuj2976 in https://github.com/dipu-bd/lightnovel-crawler/pull/1978
- Fix exiledrebels.py by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1980
- fix for lightnovelstranslations.com/ by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1988
- Fix for lightnovelpub.com by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1986
- fix for novelsemperor.com by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1987
- Fix chireads by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1985
- Browser for https://novelsonline.net by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1984
- Update sources and fix an issue in crawler template by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1989

## [3.2.6] - 2023-04-10

- Rename novel_language => language by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1936
- Version 3.2.6 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1937

## [3.2.5] - 2023-04-09

- Improve image download by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1929
- Fix PDF conversion not working #1931 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1932
- Version 3.2.5 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1933

## [3.2.4] - 2023-04-07

- Fix base url lightnovelreader by @mesmerlord in https://github.com/dipu-bd/lightnovel-crawler/pull/1860
- Fix for Novelpub template browser by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1865
- Added language, synopsis and tags support by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1869
- Better Fix for Novelpub by @zerty in https://github.com/dipu-bd/lightnovel-crawler/pull/1872
- pandanovel.org by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/1878
- freewebnovel by @SirGryphin in https://github.com/dipu-bd/lightnovel-crawler/pull/1877
- Fix 'jaomix' and 'mangastic' source by @watzeedzad in https://github.com/dipu-bd/lightnovel-crawler/pull/1875
- Fix sources & add language + tags list by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1880
- Create kolnovel.py by @Dark6ness in https://github.com/dipu-bd/lightnovel-crawler/pull/1899
- Update python-dotenv requirement from <1.0.0,>=0.15.0 to >=0.15.0,<2.0.0 by @dependabot in https://github.com/dipu-bd/lightnovel-crawler/pull/1901
- Update python-slugify requirement from <8.0.0,>=4.0.0 to >=4.0.0,<9.0.0 by @dependabot in https://github.com/dipu-bd/lightnovel-crawler/pull/1876
- fix empty JSON file error by @zimorok in https://github.com/dipu-bd/lightnovel-crawler/pull/1903
- Fix 'royalroad' source novel title and author by @Dimi1010 in https://github.com/dipu-bd/lightnovel-crawler/pull/1902
- fix: royalroad by @kuwoyuki in https://github.com/dipu-bd/lightnovel-crawler/pull/1904
- Dev by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1915
- Added synopsis to epub metadata by @OtterVersion in https://github.com/dipu-bd/lightnovel-crawler/pull/1920
- Dev by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1922
- Beautymanga has a new url by @jere344 in https://github.com/dipu-bd/lightnovel-crawler/pull/1928
- Fix selenium unable to connect to chrome in headless mode by @watzeedzad in https://github.com/dipu-bd/lightnovel-crawler/pull/1926
- 3.2.4 by @dipu-bd in https://github.com/dipu-bd/lightnovel-crawler/pull/1930

## [3.2.0] - 2022-12-09

- Adds NovelUpdates templates
- Unknown sources will use NovelUpdates as a Fallback
- Drops support for python 3.6
- Using undetected-chromebrowser as default
- Auto parse unknown sources

## [3.0.0] - 2022-10-08

Major changes in this release:

- Selenium based browser to bypass cloudflare protection
- Template support for extending the base crawler
- Lookup bot to find a template for new novel sources.
- Models for Chapter, Volume, Novel etc.
- Volume list is now optional for crawlers
- Styling updates for epub
- Minify HTML to reduce epub size
- Improve and enhance the cleaner
- Fixes a lot of sources, including webnovel
- New sources

## [2.34.0] - 2022-09-08

- Update sources
- Enable proxy only when `--auto-proxy` is passed
- Fix post request
- Discard failed images
- Use GoFile for bots

## [2.33.0] - 2022-08-26

- Enables auto proxy switching every 30s with [free-proxy](https://pypi.org/project/free-proxy/)
- Fixes download error reporting that was causing crash
- Makes the final URL input optional for the `--page` option #1161
- Fixes Change Selection not working when input argument is present
- Fixes and adds new sources

## [2.32.0] - 2022-08-20

- Refactors downloader to download images and chapters more efficiently
- Updates for a lot of sources
- Supports images for web format
- Improves images in epub
- Updates user agents
- Handle no chapter and volumes with an exception
- Re-enable 403 Forbidden message
- Dependency updates

## [2.31.0] - 2022-05-14

- Add and update sources.
- Enable login to wuxiaworld.com: https://github.com/dipu-bd/lightnovel-crawler/discussions/1360

## [2.29.0] - 2022-01-29

- Made novel search faster
- Retry on novel download failure in console bot (for searched novels)
- Fixes a few source issues

## [2.28.9] - 2021-10-15

- Reduces cover image size
- New structure in sources
- Updates rejected source list
- Updates and fix sources
- Changes user agents in scraper
- Adds gofile upload support in bots

## [2.27.1] - 2021-07-26

- [Suggestion] Let us test using a local crawler file #843
- Error: 'charmap' codec can't decode byte 0x90 #882

## [2.26.5] - 2021-07-11

- trying to fix 'chapmap' issue

## [2.26.4] - 2021-07-11

- fixes a lot of issues
- adds new sources

## [2.26.2] - 2021-05-08

- Fix startup issue
- Downgrade `cryptography` version to solve issue with rust build on old pip
- Fix always showing delete output folder confirmation

## [2.26.0] - 2021-05-06

- Download images from chapter contents #850
- Use the meta file if available to resume download #611
- Enables login on babelnovel
- Add new sources and fix sources
- Add a banner

## [2.25.1] - 2021-04-25

- 10+ new sources
- Filter out sources to search
- Bug fixes for several sources
- Discard support for python 3.5

## [2.24.5] - 2021-02-17

- Fix some minor bugs
- Update requirements

## [2.24.3] - 2021-02-12

- Adds new source
- Fixes bug #733

## [2.24.1] - 2020-12-14

- Fix issue #691 #692

## [2.24.0] - 2020-12-13

- Support python 3.9
- Replace pyinquirer with questionary
- Fix sources

## [2.22.1] - 2020-06-24

- Fix issue #512
- Add two new sources:
  - `https://jpmtl.com/`
  - `https://mangatoon.mobi/`

## [2.22.0] - 2020-06-17

- Move `src` to `lncrawl` for ease of use with pipenv
- Upgrade dependencies
- Fixes for a lot of sources thanks to @Epicpkmn11 @kuwoyuki @dipu-bd
- Get credential file and folder-id for gdrive from .env

## [2.21.0] - 2020-05-05

- Sources:
  - [novelsrock] Re-enable it and fix some issues
  - [boxnovel] Fix for novels without images #401
  - [wuxiasite] Fix image src #397
  - [wordexceprt] Fix chapter parsing #397
  - [anythingnovel] Disable it. Reason: Site broken #397
  - [rebirthonline] disabled. site moved
  - [wuxiaco] fix crawler
  - [novelfull.com] Add https base url
  - [wuxiacom] Fix searching
  - [fu_kemao] fix
  - [lnmtl] Fix volume list parsing
  - [novelraw] Fix title parsing
  - [novelfull.com] Add https base url
  - [mtled-novels] removed
- bots:
  - [discord] Remove async from cleanup_handlers
  - [discord] Update messages
  - [discord] Fix random.choice call
  - [discord] Use file logger
  - [discord] handle and report error more
  - [discord] fix linting issue on python 3.5
  - [discord] Reenable search on discord
  - [discord] Discover signal char more simply
  - [discord] save logs with shard id
  - [discord] Improve distributed processing
  - [test] Catch cloudscraper exceptions
  - [test] Add more test input

## [2.20.0] - 2020-03-23

- Update crawlers:
  - Delete comrademao.py and Remove all comrademao keywords #360 #361 #362
  - [machinetrans] Improve chapter body parsing #364
  - [mtled] disable search for cloudflare issue #365
  - [lnmtl] Fix bad volume number issue #366
  - [wuxiaworld.com] Fix Error: 'NoneType' object has no attribute 'text' #371
  - [wuxiacom] Fix title for wuxiacom crawler #382
- Bot update:
  - Fix and refactor discord bot #367 #369
  - [discord] Handle destroying more elegantly #370
  - [telegram] Only upload file to google drive when size exceeds 50mb #377
  - [discord] Cleanup handlers older than 1 day #377
  - [discord] Disable search & improve public folder access #377
  - [telegram] limit available formats #377
  - [discord] Look for novel url input at the beginning #377
  - [discord] Do not delete output folder at exit #377
  - [discord] Fix startup issue #378
  - [discord] Quote download link #380
  - [discord] Do not quote the whole url, only the filename #381
- Other updates:
  - [binders] Skip empty chapter or display no contents message #364
  - Replace cfscrape with cloudflare #365
  - Use cloudscraper in update_checker #367
  - Compress single formats together only #377

## [2.19.5] - 2020-03-04

- Bug fixes: #355
  - [lnmtl] Fix chapter numbering issue #345
  - [gravitytales] Fix chapter list and body parsing
  - Show cairosvg import error as info
- [wuxiacom] Fix chapter missing title issue #356
- Disabled search: scribblehub, wuxiasite for cloudflare issue #353
- [discord-bot] Put archives to public data if available #352

## [2.19.4] - 2020-02-25

- Bug Fix: Add pillow to `requirements.txt`

## [2.19.3] - 2020-02-23

- Update cfscrape to 2.1.1
- [novelringan] Fix duplicate body
- Fix setup_pyi
- Remove cairosvg from requirements.txt
- Install cairosvg as optional inside build script

## [2.19.2] - 2020-02-15

- New sources:
  - `https://rewayat.club`
  - `http://boxnovel.org` with search capability. @Sakari Saastamoinen
  - `https://www.worldnovel.online/`
- Remove sources:
  - `https://www.flying-lines.com`: Obfuscated content
  - `https://novelsrock.com`: 404 - Not Found
- Fix sources:
  - Remove all prettify
  - [royalroad] Clean contents
  - [royalroad] Fix search
  - [test] Update www.tiknovel.com input
- Replace download links for windows and linux standalone
- [.travis.yml] check syntax before running script
- [crawler] Fix removing the next <br> tags
- [test bot] reverse format, update inputs and tests
- Enable specifying text direction in crawler
- Fix binders/web.py
- Use GITHUB_TOKEN instead of password for posting issue from test bot

## [2.19.1] - 2020-01-07

- New source: <http://tiknovel.com>
- [listnovel] fix title parsing
- [novelfull] Fix get chapter list on non-paginated links
- [.appveyor] add --no-cache-dir to install
- [test/post_github] Fix strftime format specs

## [2.19.0] - 2020-01-06

- **Breaking Change**
  - Move folder `src/spiders` to `src/sources`
  - Auto import all spiders in `src/source/__init__.py`
  - To add new source, no need to update `__init__.py` file from now on, just provide `base_url` property to the subclass of the `Crawler` you have created. It can be a string or an array of strings. See existing sources in `src/sources/` folder for example.
  - [sources/_template.py] -> update comments
- New sources:
  - `tomotranslations.com`
  - `https://4scanlation.com/`
  - `http://www.tiknovel.com/`
  - `https://listnovel.com`
  - `https://www.wuxialeague.com/`
  - `http://liberspark.com`
  - `https://webnovelindonesia.com`
- Disabled or removed sources:
  - `https://myoniyonitranslations.com/`
  - `https://www.jieruihao.cn/`
- Feature updates:
  - [console] by default only generate epub format
  - #283 Feature request: Adding Chapter Count To Volume
- Bug fixes:
  - fix gravitytales parsing bug 282 @diogenes895
  - fix content select for wuxiasite @diogenes895
  - [webnovel.com] Chapters in "Table of Contents" isn't numbered
  - [gravitytales] fix content formatting
  - [wuxiasite] keep old style chapter content recognizer, just in case
  - [translateindo] remove unwanter characters from author name
  - [worldnovelonline] Disable search cause it takes too long to respond
  - [wuxiaco] update base url
  - [test bot] Ignore HTTPError (do not report them to issues)
  - [test-bot] define output formats manually
- Updates to test bot
  - [test] change how to process errors
  - Add or update more inputs in test_inputs.py
  - [test bot] from requests import ConnectionError
- [setup_pyi.py] Use hidden import spec for src/sources
- Create scripts folder for publish scripts
- [crawler.py] Add `verify=False` and `timeout=2.5 minutes` for `get_response`
- [requirements.txt] Bump version: beautifulsoup4, js2py

## [2.18.0] - 2019-12-24

- New sources:
  - <https://www.aixdzs.com>
  - <https://webnovelonline.com>
- Fixed or updated sources:
  - [mtled-novels] Add support for login
  - [webnovel] Remove pirate text
  - [creativenovels] clean up nag spans and style tagbarf @tidux
  - [wuxiacom] ul-tags used for dialogue removed by crawler
  - [wuxiacom] dialogue missing line breaks
  - [zenithnovels] fix chapter list ordering
  - [qidiancom] fix: get volume list from ajax call
- Bots:
  - [test] Refactoring
  - [test] Changed test inputs for some sources
  - [console] fix: some arguments are not showing in help
  - [console] Add two more argument options:
    - `--filename NAME`: Set the output file name
    - `--filename-only`: Skip appending chapter range with file name
- Testing: Update .travis.yml, .appveyor.yml to support for python 3.8
- Raise error if response status code is not 200 in crawler.py
- Remove useless logging from novel-info in most crawlers
- Raise a ConnectionError on improper html document
- Update chapter and volume title: do not set default title unless empty

## [2.17.1] - 2019-12-08

- New sources:
  - https://novelringan.com/ #252 @yudilee
  - https://wuxiaworld.site/ #251 @yudilee
  - https://kiss-novel.com/ #240 @yudilee
- Updated sources:
  - [readln] Do not display unncessary exceptions
  - [creativenovels] Extract the security key for chapter list
  - [kisslightnovels] Remove badge from title
  - [babelnovel] Do not display limited free chapters in for now
  - [webnovel] Fix content formatting
  - [readnovelfull] Parse old style chapter content
  - [babelnovel] Ignore error if no cssUrl is available
- Remove sources:
  - [jieruihao] Site no longer available
- Add tests for kiss-novel and machine-translation

## [2.17.0] - 2019-12-03

- New sources:
  - <https://ranobelib.me/> @juh9870
  - <https://www.flying-lines.com/>
- Fix Heroku:
  - Added Calibre ebook and node buildpack @NNTin
  - Added required package.json
  - Fix: mkdir threw error when already exists
- Bot updates:
  - [console] Enable output choice and use list instead of confirm
  - [discord] Enable multiple format choosing
- Fix sources:
  - [babelnovel] Recognize limited free novel chapters
  - [webnovel] Hide locked chapters and fix chapter download
  - [babelnovel] Fix issue with url @yudilee
  - [readnovelfull.com] Fix get chapter body @yudilee
  - [worldnovelonline] Get chapter list in chunk of 100 @yudilee
  - [creativenovels ] fix chapter listing @tidux
  - [machinetransorg] minor fix @yudilee
- Refactoring:
  - Split bot/console.py into multiple parts
  - Rename method: bind_books -> generate_books
- Fix `cfscrape` @yudilee
- Fix test.py

## [2.16.2] - 2019-11-10

- New sources:
  - https://id.mtlnovel.com/
  - https://www.shinsori.com/
- Fix fanfiction
- Add text_unidecode resource with setup_pyi
- Use win_unicode_console to fix #214

## [2.16.1] - 2019-10-26

- New sources:
  - `www.machine-translation.org`
  - `www.fanfiction.net`
  - `www.mtlnovel.com`
  - `wordexcerpt.com`
  - `translateindo.com`
- Fix `https://worldnovel.online`
- [babelnovel] Remove locked chapters from listing
- Convert downloaded cover into png before saving
- Upgrade requirements.txt

## [2.16.0] - 2019-10-17

- Add new crawler: `https://www.qidian.com/` (chinese)
- Fix 8 crawlers: babelnovel, kisslightnovel, worldnovel.online, novelfull, wuxiacom, gravitytales, tapread, rebirthonline.
- Improvement of console argument parser
- Heroku deployment support
- Add tests for some crawlers
- Minor housekeeping and formatting
- Add boolean field `title_lock` with volume items to not format the volume title with default formatter.
- Add boolean field `title_lock` with chapter items to not format the chapter title with default formatter.
- Add boolean field `body_lock` with chapter items to not format the chapter body with default formatter.

## [2.15.1] - 2019-09-22

- Fix console-bot issue with novel-url recognition

## [2.15.0] - 2019-09-21

- Fix chapter range selection
- New source: **novelonlinefull**
- Fix babelnovel, tapread, & webnovelonline
- Display rejected source warning
- Remove cairosvg exception at loading
- Update argument list to console bot
- Add new argument: `list-sources` to list all supported sources
- Minor update to test-bot

## [2.14.2] - 2019-08-30

- [crawler.py] Add method: is_relative_url
- Add all racovimge templates
- Fix racovimge templates that cause cairosvg to crash
- Fix 4scanlation
- Change html_style loader and minifier
- Update issue templates
- Fix setup_pyi and update version
- Removed yukinovel.id

## [2.14.1] - 2019-08-27

- Add cairosvg data files to fix standalone package
- Remove some italic illegible fonts
- Improve and cleanup download and generate cover
- [test] Add worldnovel.online to ignore list

## [2.14.0] - 2019-08-24

- [display] Add linux bundle link on `new_version_news`
- Fix jinja2 template loader path (cover image generator)
- Add source: https://kisslightnovels.info
- [console bot] Add a back button in novel selection
- [console bot] Add change range selection option
- Remove prev-next chapter nav in wuxiacom
- [epub] Change cover image size
- [downloader] Remove volume title from chapter body
- [calibre] Add header template for pdf
- New option: `--add-source-url` to append source url at the end of each chapter

## [2.13.6] - 2019-08-20

### Changes since 2.13.0

- Add https://www.asianhobbyist.com
- Add `noscript` tag to `bad_tags` in `crawler.py`
- Add source url at the end of each chapters
- Improve update checker
- Create local copy of racovimge to resolve dependencies in pyinstaller
- Remove dependency `racovimge` and degrade `python-slugify`
- Remove some problematic templates of `racovimge`
- Use stable version of pip in publish
- Update setup scripts to clear build errors

## [2.13.0] - 2019-08-16

### Changes

- Fix volume title taking a single page
- Fix bot api file upload limitation error message
- Fix binder issue of modifying output_formats
- Fix meinovel crawler
- Add new crawler for jieruihao.cn
- Fix yukinovel.me
- Fix m.romanticlovebooks.com
- Add cairosvg dependency to generate cover image
- Add test for www.jieruihao.cn
- `[crawler.py]` Remove pirate tag in clean_contents
- Update cfscrape
- Improve error logging
- Remove old binders

## [2.12.1] - 2019-08-13

- Remove novelgo.id
- Fix binders

## [2.12.0] - 2019-08-12

- Use CALIBRE to convert epub to other output formats
- Fix webnovel by removing unknown tag
- Add source: novelgo.id

## [2.11.1] - 2019-08-03

Changes since 2.11.0:

- Fortify `discord.py` against sudden crash related to session issues.
- Add source: https://www.wattpad.com/
- Fix source: https://babelnovel.com/
- `[novel_search.py]`: Cleanup and finish progressbar when done.

## [2,11.0] - 2019-07-13

- Upgrade discord bot.
- Use `recovimge` as fallback to generate cover.
- Cleanup progress bar on finish.
- Improve setup and publish script to support all platforms.
- Clean chinese texts from novel contents.
- Remove chapter and volume list logs from novel info
- Add new crawler: rebirthonline
- `[novelfull]` Call clean_contents on chapter body.

## [2.10.1] - 2019-06-29

- Removed `comrademao`, on request of the owner.

## [2.10.0] - 2019-06-23

```
- Rename source folder `lncrawl` -> `src`
- [babelnovel] Clean mumbo contents
- [creativenovels] Fix empty body
- [romanticlovebooks] Fix chapter body
- Add source: https://light-novel.online/
- Fix telegram bot cannot show progress
- Make automated bug report from test-bot
```

## [2.9.13] - 2019-06-15

- Fix crawler: babelnovel
- Fix crawler: novelall

## [2.9.0] - 2019-03-15

- A lot of bug fixing
- Whole new search feature
- New sources

## [2.7.12] - 2019-02-14

- Bug fixing
- New sources

## [2.6.4] - 2019-01-09

### Changes since 2.6.0

- Added support
  - http://fullnovel.live/
  - https://www.novelall.com/
- Fix login issue for LNMTL
- Fix chapter number parsing for LNTML
- Change app directory structure
- Remove tests (temporary)
- Add argument: `--suppress` to supress all outputs
- Add argument: `--output` or `-o` to get **output path**
- Fix `extract_contents` in file: `crawler.py`

## [2.6.0] - 2018-12-10

### Changes since 2.5.10

- Implement **novel searching**
- Fix lnindo
- Fix boxnovel's title and image parser
- Raise exception on unrecognized url instead of exiting directly

## [2.5.10] - 2018-12-05

### Changes from 2.5.0

- Add new sites:
  - https://webnovel.online
  - https://romanticlovebooks.com
  - https://m.wuxiaworld.co
  - https://m.wuxiaworld.com
- Add auto update checker
- Display an error message if the app stops by an Exception.
- Fix volume title parsing issue with LNMTL
- Separate assets and convert them to python script before publishing
- `crawler.py`: Use 1 based indexing in `get_chapter_index_of`
- Some minor bug fixing

## [2.5.0] - 2018-12-02

### Changes since 2.4.1

- Add an argument parser. Access it by, `lncrawl -h`
- Add an **INTRO** page to _epub_ and _mobi_
- Enable **HTML** binding with progress percentage
- Source input choice is _not necessary_ anymore
- Use 1 based indexing in `Crawler.get_chapter_index_of`
- Keep track of last visited URL
- A lot of fixing and refactoring
- Supports WINDOWS now

## [2.4.1] - 2018-11-29

### Changes since 1.4.0

- Rename project to **Lightnovel Crawler** everywhere.
- New sources: **Boxnovel**, **NovelPlanet**, **Idquidian**, **lnindo**, **WuxiaWorldOnline**
- New output: **Text**
- Created a new interactive prompt.
- Improve crawling and binding process
- Create a template Crawler object
- Improve chapter title and body parser
- _Download kindlegen only when necessary_
- Do not pack by volumes by default
- Force UTF-8 encoding of response
- And many more small improvements

## [1.4.0] - 2018-09-04

Changes from v1.3.3

- Fix chapter indexing problem

## [1.2.4] - 2018-07-20

### Changes

- Fixed KindleGen not working on Windows
- Fix help info

## [1.2.3] - 2018-07-17

### Fixes

- Fixed error caused by invalid symbols

[4.10.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.9.0...v4.10.0
[4.9.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.8.0...v4.9.0
[4.8.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.7.0...v4.8.0
[4.7.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.6.0...v4.7.0
[4.6.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.5.0...v4.6.0
[4.5.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.4.0...v4.5.0
[4.4.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.3.1...v4.4.0
[4.3.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.3.0...v4.3.1
[4.3.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.2.1...v4.3.0
[4.2.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v4.0.0...v4.2.1
[4.0.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.10.1...v4.0.0
[3.10.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.9.3...v3.10.1
[3.9.3]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.9.0...v3.9.3
[3.9.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.8.1...v3.9.0
[3.8.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.8.0...v3.8.1
[3.8.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.7.5...v3.8.0
[3.7.5]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.7.4...v3.7.5
[3.7.4]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.7.2...v3.7.4
[3.7.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.7.1...v3.7.2
[3.7.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.7.0...v3.7.1
[3.7.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.6.0...v3.7.0
[3.6.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.5.1...v3.6.0
[3.5.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.5.0...v3.5.1
[3.5.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.4.2...v3.5.0
[3.4.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.4.0...v3.4.2
[3.4.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.3.2...v3.4.0
[3.3.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.3.1...v3.3.2
[3.3.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.3.0...v3.3.1
[3.3.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.10...v3.3.0
[3.2.10]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.9...v3.2.10
[3.2.9]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.8...v3.2.9
[3.2.8]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.7...v3.2.8
[3.2.7]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.6...v3.2.7
[3.2.6]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.5...v3.2.6
[3.2.5]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.4...v3.2.5
[3.2.4]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.2.0...v3.2.4
[3.2.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v3.0.0...v3.2.0
[3.0.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.34.0...v3.0.0
[2.34.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.33.0...v2.34.0
[2.33.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.32.0...v2.33.0
[2.32.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.31.0...v2.32.0
[2.31.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.29.0...v2.31.0
[2.29.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.28.9...v2.29.0
[2.28.9]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.27.1...v2.28.9
[2.27.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.26.5...v2.27.1
[2.26.5]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.26.4...v2.26.5
[2.26.4]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.26.2...v2.26.4
[2.26.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.26.0...v2.26.2
[2.26.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.25.1...v2.26.0
[2.25.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.24.5...v2.25.1
[2.24.5]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.24.3...v2.24.5
[2.24.3]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.24.1...v2.24.3
[2.24.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.24.0...v2.24.1
[2.24.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.22.1...v2.24.0
[2.22.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.22.0...v2.22.1
[2.22.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.21.0...v2.22.0
[2.21.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.20.0...v2.21.0
[2.20.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.19.5...v2.20.0
[2.19.5]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.19.4...v2.19.5
[2.19.4]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.19.3...v2.19.4
[2.19.3]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.19.2...v2.19.3
[2.19.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.19.1...v2.19.2
[2.19.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.19.0...v2.19.1
[2.19.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.18.0...v2.19.0
[2.18.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.17.1...v2.18.0
[2.17.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.17.0...v2.17.1
[2.17.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.16.2...v2.17.0
[2.16.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.16.1...v2.16.2
[2.16.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.16.0...v2.16.1
[2.16.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.15.1...v2.16.0
[2.15.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.15.0...v2.15.1
[2.15.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.14.2...v2.15.0
[2.14.2]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.14.1...v2.14.2
[2.14.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.14.0...v2.14.1
[2.14.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.13.6...v2.14.0
[2.13.6]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.13.0...v2.13.6
[2.13.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.12.1...v2.13.0
[2.12.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.12.0...v2.12.1
[2.12.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.11.1...v2.12.0
[2.11.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2,11.0...v2.11.1
[2,11.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.10.1...v2,11.0
[2.10.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.10.0...v2.10.1
[2.10.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.9.13...v2.10.0
[2.9.13]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.9.0...v2.9.13
[2.9.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.7.12...v2.9.0
[2.7.12]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.6.4...v2.7.12
[2.6.4]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.6.0...v2.6.4
[2.6.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.5.10...v2.6.0
[2.5.10]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.5.0...v2.5.10
[2.5.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v2.4.1...v2.5.0
[2.4.1]: https://github.com/lncrawl/lightnovel-crawler/compare/v1.4.0...v2.4.1
[1.4.0]: https://github.com/lncrawl/lightnovel-crawler/compare/v1.2.4...v1.4.0
[1.2.4]: https://github.com/lncrawl/lightnovel-crawler/compare/v1.2.3...v1.2.4
[1.2.3]: https://github.com/lncrawl/lightnovel-crawler/releases/tag/v1.2.3
