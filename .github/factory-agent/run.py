#!/usr/bin/env python3
"""Take one task to a merged pull request, with one AI agent that works and one that reviews.

  1. The worker writes the change and opens a draft pull request, or adds the change to one that is
     still open.
  2. This program checks the change (checks.py) and waits for the tests.
  3. The reviewer comments on the lines, then approves the change or asks for fixes.

A problem in step 2 or 3 goes back to the worker, twice at most. In the end this program merges the
change, or asks the owner on the pull request. Without a pull request, the run fails and opens an
issue, unless the task offers to end with `Nothing to do:`. README.md beside this file has the
picture.

The agents (agent.py) run in Anthropic's cloud, and each one is its own bot on GitHub. This program
runs in GitHub Actions. It holds the keys of both bots, so it never runs what an agent wrote.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.with_name("dependency-factory")))
import factory  # the lockfile checks and GitHub helpers that both lanes use
from agent import Agent, Bot, sign_in
from checks import Problem, check_change, check_tests, shortened

# Limits for one task. The Console workspace also has a monthly one.
MAX_DOLLARS = 5
MAX_FIXES = 2  # how often a problem goes back to the worker before the owner gets it
MAX_MOVES = 60  # how many changes in the lockfiles the comment for the owner lists

# How a worker ends a task without a change. An upgrade does not offer this, because it has to change
# something.
NOTHING = "Nothing to do:"


def read(path: str):
    """Read from GitHub's API, and survive a moment without it."""
    return factory.wait_for(lambda: json.loads(factory.run("gh", "api", path)), minutes=2)


class Task:
    """One task on its way to a merge, or to the owner."""

    def __init__(self, title: str, text: str, worker: Bot, reviewer: Bot):
        self.title, self.text, self.repo = title, text, worker.repo
        self.owner = self.repo.split("/")[0]
        run, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
        self.branch = f"factory-agent/{run}-{attempt}"
        self.link = f"{os.environ['GITHUB_SERVER_URL']}/{self.repo}/actions/runs/{run}"
        self.bots = {"worker": worker, "reviewer": reviewer}
        self.client, self.agents = sign_in(), []
        # The commit that was checked last, what changes in its lockfiles, and if the tests passed
        self.commit, self.moves, self.passed = None, None, False
        # If the worker added to an older pull request, the last commit from before this task
        self.earlier = None

    def run(self) -> str:
        """Do the task, and return the line to report."""
        name, before = self.bots["worker"].name, self.open_pulls()
        worker = self.start(
            "worker",
            factory.run("git", "rev-parse", "HEAD"),
            self.title,
            f"# {self.title}\n\n{self.text}\n\n# Where it goes\n\n"
            f"Commit as `{name} <{name}@users.noreply.github.com>` and push to the new branch "
            f"`{self.branch}`. Then open a draft pull request from it to `main` in `{self.repo}`, "
            f"with the title of this task.{self.offer(before)}",
        )
        stopped = worker.finish()
        self.follow(worker, before)
        if not (pull := self.find_pull()):
            said = worker.last_words()
            nothing = NOTHING in self.text and said.lstrip("*`").startswith(NOTHING)
            if nothing and stopped == "end_turn":
                return said
            raise factory.FactoryError(f"no pull request ({stopped}): {said}")
        link = pull["html_url"]
        factory.report(f"Its pull request: {link}")
        try:
            reasons = self.get_approval(worker, stopped)
            if self.earlier:
                reasons.append("it already waited for you before this change")
            if os.environ.get("FACTORY_AGENT_MERGES") != "true":
                reasons.append("the agents may not merge anything yet (`FACTORY_AGENT_MERGES`)")
        except factory.FactoryError as error:  # The owner can still use what is there.
            reasons = [str(error)]
        if not (pull := self.find_pull()):
            return f"Somebody closed or merged {link}, so this task is over."
        if self.commit not in (None, pull["head"]["sha"]):
            reasons.append("it has a newer commit, which nobody checked")
        self.on_github("worker", "pr", "ready", link)
        return self.ask_owner(link, reasons) if reasons else self.merge(link)

    def get_approval(self, worker: Agent, stopped: str) -> list[str]:
        """Send each problem back to the worker, until the tests pass and the reviewer approves.

        Return any reasons why the owner has to decide.
        """
        what = ""
        for fixes in range(MAX_FIXES + 1):
            if stopped != "end_turn":
                raise factory.FactoryError(f"the worker did not finish: {stopped}")
            if not (pull := self.find_pull()):
                raise factory.FactoryError("somebody closed the pull request")
            # An argument can convince a reviewer, but not a program or a test.
            if pull["head"]["sha"] == self.commit and not self.passed:
                said = worker.last_words()
                raise factory.FactoryError(f"{what} The worker changed nothing and says: {said}")
            try:
                return self.check(pull)
            except Problem as problem:
                what = problem.args[0]
                factory.report(what)
                if fixes == MAX_FIXES:
                    raise factory.FactoryError(f"after {fixes} fixes: {what}") from None
                text = [*problem.args, "Fix this on the same branch and push it. Then stop."]
                stopped = worker.wake("\n\n".join(text), self.cents_for(worker))

    # The agents

    def start(self, kind: str, commit: str, title: str, text: str) -> Agent:
        cents = self.cents_for(None)
        agent = Agent(self.client, kind, self.bots[kind], commit, title, text, cents)
        self.agents.append(agent)
        return agent

    def cents_for(self, agent: Agent | None) -> int:
        """What this agent may cost in total, so that the whole task stays below its limit."""
        cents = MAX_DOLLARS * 100 - sum(a.cents() for a in self.agents if a is not agent)
        if cents <= (agent.cents() if agent else 0):
            raise factory.FactoryError(f"this task has used up its ${MAX_DOLLARS}")
        return cents

    def close(self) -> None:
        for agent in self.agents:
            with contextlib.suppress(Exception):  # the token runs out within the hour anyway
                agent.close()

    # The pull request

    def on_github(self, kind: str, *command: str) -> str:
        """Act as one of the bots, with a new token."""
        return factory.as_bot(self.bots[kind].token(), "gh", *command)

    def open_pulls(self) -> list[dict]:
        """The worker's pull requests. Anybody could open one from its branches, so look who did."""
        ours, name = f"{self.owner}:factory-agent/", self.bots["worker"].name
        return [
            p
            for p in read(f"repos/{self.repo}/pulls?base=main&per_page=100")
            if p["head"]["label"].startswith(ours) and p["user"]["login"] == name
        ]

    def find_pull(self) -> dict | None:
        """The pull request of this task."""
        return next((p for p in self.open_pulls() if p["head"]["ref"] == self.branch), None)

    def offer(self, pulls: list[dict]) -> str:
        """Name the open pull requests that this task may go into. An upgrade always stays alone."""
        pulls = [p for p in pulls if not factory.is_upgrade(p["title"])]
        if not pulls or factory.is_upgrade(self.title):
            return ""
        listed = [f"- {p['number']}, branch `{p['head']['ref']}`: {p['title']}" for p in pulls]
        return (
            "\n\nThese pull requests of yours are still open. Your instructions say when a change "
            "belongs in one of them. Then push to its branch, and open no other.\n\n"
        ) + "\n".join(listed)

    def follow(self, worker: Agent, before: list[dict]) -> None:
        """If the worker added its change to an older pull request, go on with that one."""
        heads = {p["number"]: p["head"]["sha"] for p in before}

        def is_used(pull: dict) -> bool:
            branch, head = pull["head"]["ref"], heads.get(pull["number"])
            if not head:
                return branch == self.branch
            newest = read(f"repos/{self.repo}/commits/heads/{branch}")
            # The owner can add a commit too, for example with "Update branch".
            author = (newest["author"] or {}).get("login")
            return newest["sha"] != head and author == self.bots["worker"].name

        used = [p for p in self.open_pulls() if is_used(p)]
        if len(used) > 1:
            links = ", ".join(p["html_url"] for p in used)
            raise factory.FactoryError(f"the worker used more than one pull request: {links}")
        if not used or used[0]["number"] not in heads:
            return
        (pull,) = used
        self.branch, self.earlier = pull["head"]["ref"], heads[pull["number"]]
        title = f"{pull['title']}; {self.title}"[:250]  # GitHub allows 256
        text = f"{pull['body'] or ''}\n\n# {self.title}\n\n{worker.last_message()}"
        # As a draft, nobody can merge it before the new commit is checked. That commit has already
        # cancelled the approval, so the task can also go on without this.
        with contextlib.suppress(factory.FactoryError):
            self.on_github("worker", "pr", "ready", pull["html_url"], "--undo")
        path = f"repos/{self.repo}/pulls/{pull['number']}"
        new = ("-f", f"title={title}", "-f", f"body={text}")
        self.on_github("worker", "api", "-X", "PATCH", path, *new)

    def check(self, pull: dict) -> list[str]:
        """Check, test and review the newest commit on top of the newest main.

        Return any reasons why the owner has to decide.
        """
        self.commit = pull["head"]["sha"]
        for _ in range(3):
            self.moves, self.passed = None, False
            if self.compare(self.commit)[0]:
                self.commit = self.add_new_main(pull)
            _, base = self.compare(self.commit)
            self.moves, reasons = check_change(base, self.commit)
            check_tests(self.repo, self.commit)
            self.passed = True
            reasons += self.review(pull, base)
            if reasons or not self.compare(self.commit)[0]:
                return reasons
        raise factory.FactoryError("main moved three times during the tests and the review")

    def compare(self, commit: str) -> tuple[int, str]:
        """How many commits of main the branch lacks, and the newest one that it has."""
        result = read(f"repos/{self.repo}/compare/main...{commit}")
        return result["behind_by"], result["merge_base_commit"]["sha"]

    def add_new_main(self, pull: dict) -> str:
        """Let GitHub merge the newest main into the branch, and return the new commit."""
        update = f"repos/{self.repo}/pulls/{pull['number']}/update-branch"
        expected = ("-f", f"expected_head_sha={self.commit}")
        try:
            self.on_github("worker", "api", "-X", "PUT", update, *expected)
        except factory.FactoryError as error:
            said = textwrap.indent(str(error), "> ")
            raise Problem(
                "`main` has moved, and GitHub cannot merge it into the branch.",
                f"{said}\n\nMerge `origin/main` into the branch yourself.",
            ) from None

        def updated():
            head = read(f"repos/{self.repo}/commits/heads/{self.branch}")["sha"]
            return head if head != self.commit else None

        if not (head := factory.wait_for(updated, minutes=3)):
            raise factory.FactoryError("GitHub did not merge the newest main into the branch")
        return head

    def review(self, pull: dict, base: str) -> list[str]:
        """Give the change to a new reviewer. Its verdict is the review that it submits on GitHub.

        Return a reason for the owner to decide, unless the reviewer's approval is enough.
        """
        number, moves = pull["number"], "\n".join(self.moves)
        moves, said = (textwrap.indent(text or "Nothing.", "> ") for text in (moves, pull["body"]))
        known, earlier = len(self.reviews_of(number)), ""
        if self.earlier:
            earlier = (
                "The pull request was open before, and the worker added this task to it. The commits "
                f"up to `{self.earlier}` are from earlier tasks, which its text explains.\n\n"
            )
        reviewer = self.start(
            "reviewer",
            base,  # so its instructions in the repository are those of main, not of the change
            f"Review: {self.title}",
            f"Review pull request {number} in `{self.repo}`, and submit your review on GitHub. Its "
            f"branch is `{self.branch}`, and the commit to review is `{self.commit}`.\n\n"
            f"# The task that the worker got\n\n{self.title}\n\n{self.text}\n\n{earlier}"
            f"# What changes in the lockfiles\n\n{moves}\n\n"
            f"# What the worker says\n\n{said}\n\n{self.discussion(number)}",
        )
        stopped = reviewer.finish()
        if not (reviews := self.reviews_of(number)[known:]):
            return [f"the reviewer submitted no review ({stopped}): {reviewer.last_words()}"]
        if reviews[-1]["state"] == "CHANGES_REQUESTED":
            asked = self.discussion(number, only=reviews[-1]["id"])
            raise Problem("The reviewer asks for changes.", asked)
        if reviews[-1]["state"] != "APPROVED":
            return ["the reviewer leaves it to you, and its review says why"]
        fields = ("--json", "reviewDecision", "-q", ".reviewDecision")
        if factory.run("gh", "pr", "view", pull["html_url"], *fields) != "APPROVED":
            return ["it changes files that need your approval (`.github/CODEOWNERS`)"]
        return []

    def reviews_of(self, number: int) -> list[dict]:
        """What the reviewer bot has submitted about the commit, the newest last."""
        reviews = read(f"repos/{self.repo}/pulls/{number}/reviews?per_page=100")
        name = self.bots["reviewer"].name
        return [
            r
            for r in reviews
            if (r["user"] or {}).get("login") == name and r["commit_id"] == self.commit
        ]

    def discussion(self, number: int, only: int | None = None) -> str:
        """The reviews and the comments on lines so far, or only those of one review.

        An agent takes what this program sends as our own words, and anybody can comment on a public
        repository. So this leaves out what anybody but the bots and the owner wrote, and quotes the
        rest, because a text could otherwise add a heading that names the owner.
        """
        known, parts = {self.owner, *(bot.name for bot in self.bots.values())}, []
        for kind, belongs_to in (("reviews", "id"), ("comments", "pull_request_review_id")):
            for item in read(f"repos/{self.repo}/pulls/{number}/{kind}?per_page=100"):
                author = (item["user"] or {}).get("login")
                if author not in known or not item["body"] or only not in (None, item[belongs_to]):
                    continue
                where = "review"
                if kind == "comments":
                    line = item["line"] or item["original_line"]
                    where = f"comment {item['id']} on {item['path']}, line {line}"
                parts.append(f"## {author}, {where}\n\n{textwrap.indent(item['body'], '> ')}")
        return "\n\n".join(parts)

    # The end

    def ask_owner(self, link: str, reasons: list[str]) -> str:
        """Tell the owner on the pull request that it is their turn, and why."""
        why = "\n".join(f"- {reason}" for reason in reasons)
        changes = "What changes in the lockfiles was not checked."
        if self.moves is not None:
            moves = "\n".join(shortened(self.moves, MAX_MOVES)) or "nothing"
            changes = f"What changes in the lockfiles at {self.commit}:\n\n```text\n{moves}\n```"
        also = f"It now has another change, too: {self.title}. " if self.earlier else ""
        text = (
            f"@{self.owner}, please merge or close this one. {also}It waits for you because:\n\n"
            f"{why}\n\n"
            f"{changes}\n\n[What the agents did]({self.link})"
        )
        self.on_github("reviewer", "pr", "comment", link, "--body", text)
        reviewers = f"repos/{self.repo}/pulls/{link.rsplit('/', 1)[1]}/requested_reviewers"
        self.on_github("reviewer", "api", reviewers, "-f", f"reviewers[]={self.owner}")
        return f"{link} waits for the owner because:\n\n{why}"

    def merge(self, link: str) -> str:
        text = f"An AI agent wrote this change, and a second one reviewed it.\n\n{self.link}"
        token = self.bots["reviewer"].token()
        merged = factory.merge(self.repo, link, self.commit, self.title, text, token)
        with contextlib.suppress(factory.FactoryError):  # a leftover branch is harmless
            branch = f"repos/{self.repo}/git/refs/heads/{self.branch}"
            self.on_github("worker", "api", "-X", "DELETE", branch)
        if (state := factory.deployed(self.repo, merged)) != "succeeded":
            raise factory.FactoryError(f"merged {link}, but the production deploy {state}")
        return f"Merged and deployed {link}"


def main() -> int:
    repo, title = os.environ["GITHUB_REPOSITORY"], os.environ["TITLE"]
    if sys.argv[1:] == ["--failed"]:  # the workflow's last step, after a failure in any other
        factory.ask_for_help(repo, os.environ["GITHUB_RUN_ID"], f"{title}: {os.environ['REASON']}")
        return 0
    try:
        # Taken out of the environment, so no command that this program starts can see a key.
        bots = [
            Bot(repo, os.environ[f"{app}_CLIENT_ID"], os.environ.pop(f"{app}_PRIVATE_KEY"))
            for app in ("FACTORY_APP", "REVIEWER_APP")
        ]
        factory.report(f"## {title}\n\n{os.environ['TASK']}")
        with contextlib.closing(Task(title, os.environ["TASK"], *bots)) as task:
            factory.report(task.run())
    except Exception as error:  # Nobody watches these runs, so the last step opens an issue.
        reason = " ".join(str(error).split()) or type(error).__name__
        factory.report(f"**Stopped:** {reason}")
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"reason={reason}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
