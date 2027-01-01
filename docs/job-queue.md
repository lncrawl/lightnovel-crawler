# The job queue

The app does its work in jobs. What somebody asks for, such as a whole novel, is a **request**, and each part of it, such
as one chapter, is a **step**. Both are jobs, and both wait in the same queue.

## How the next job is picked

[![How the job queue picks the next job, from the tier of a user to the runner](../res/diagrams/job-queue.png)](../res/diagrams/job-queue.png)

- **The priority comes from the tier of the user** when the request is made, and its steps get the same. The queue only
  reads the priority, never the tier. An administrator can change it on a request.
- **The queue picks a request first, and then its oldest step.** Of the requests with the same priority, one whose user has
  nothing running goes first, and then the one with the fewest steps left. So a new request starts as soon as a runner is
  free, and many long ones end one after the other, and not all of them late.
- **Every runner goes by the priority.** A lower tier gets the runners that no higher one has a job for, so it can wait
  while those are busy.
- **A site takes one to three jobs at a time**, so more requests for the same site share those. A runner that the site
  has no room for goes on with the next request for another site, also of a lower tier. What waits for its site says so.
- **A request over the open limit is refused.** One over the running limit waits until another one of the user ends.
- **Steps and chapters that are opened to read** do not wait for the running limit.
- **The app on your own computer has no limits**, as its user is a Sage.

## What happens to a running job

[![What a running job can become, and what happens when a request with a higher priority arrives](../res/diagrams/running-job.png)](../res/diagrams/running-job.png)

- **A runner holds a job only for its own part.** A request with steps stays running after that, until the last step ends.
- **A failed step does not stop the others.** The request counts it and goes on.
- **A higher priority never interrupts a step.** It is next when a runner is free, so a lower request can show as running
  while all of its steps wait.
- **An interrupted job keeps its place in the queue**, and runs again after the restart or the pause.

## Where it is in the code

| What                                            | Where                                                                   |
| ----------------------------------------------- | ----------------------------------------------------------------------- |
| The limits and the priority of each tier        | [services/accounts/access.py](../lncrawl/services/accounts/access.py)   |
| Which requests are refused                      | [services/jobs/insert.py](../lncrawl/services/jobs/insert.py)           |
| Which job is next                               | [services/jobs/queue.py](../lncrawl/services/jobs/queue.py)             |
| How a job ends, and how the one above counts it | [services/jobs/progress.py](../lncrawl/services/jobs/progress.py)       |
| The runners                                     | [services/scheduler/runner.py](../lncrawl/services/scheduler/runner.py) |
| What each type of job does                      | [services/scheduler/handlers/](../lncrawl/services/scheduler/handlers/) |
