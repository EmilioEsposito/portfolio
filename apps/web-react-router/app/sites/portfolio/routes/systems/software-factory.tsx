import type { ReactNode } from "react";
import { Link } from "react-router";
import { ExternalLink, Globe, ShieldAlert, type LucideIcon } from "lucide-react";
import SoftwareFactoryDiagram, {
  ActorIcon,
  type Actor,
} from "~/sites/portfolio/components/software-factory-diagram";
import { buildUrl, generateCanonicalLink, generatePageMeta } from "~/sites/portfolio/lib/seo";

const REPOSITORY = "https://github.com/EmilioEsposito/portfolio";
const FACTORY = "https://github.com/EmilioEsposito/software-factory";

const page = {
  path: "/systems/software-factory",
  title: "A software factory for security updates and production errors",
  description:
    "What a software factory is, shown on a small one that fixes security alerts and production errors with scripts, two AI agents and a person, and one real upgrade followed from the alert to production.",
};

export const meta = () => generatePageMeta(page);
export const links = () => [generateCanonicalLink(buildUrl(page.path))];

const link = "underline underline-offset-4";
const prose = "text-sm leading-6 text-muted-foreground";

function Pull({ number }: { number: number }) {
  return (
    <a href={`${REPOSITORY}/pull/${number}`} target="_blank" rel="noopener noreferrer" className={link}>
      #{number}
    </a>
  );
}

const roles: { name: string; aka: string; actor: Actor; decides: string }[] = [
  {
    name: "Script",
    aka: "deterministic automation",
    actor: "script",
    decides:
      "Which alerts are routine: the fix keeps the same major version, is at least three days old, and matches the hash on npm or PyPI. An alert for a package that no test covers goes to the worker, and one without a fix waits. For errors, which ones are new or came back.",
  },
  {
    name: "Worker",
    aka: "maker, generator",
    actor: "agent",
    decides:
      "How to make the change, or that an error needs none. With several errors, also which ones matter most. It can push only to its own branches, and it cannot approve or merge.",
  },
  {
    name: "Reviewer",
    aka: "checker, evaluator",
    actor: "agent",
    decides:
      "Whether the change is right. It can approve, ask for changes or leave it to me, and it cannot push or merge.",
  },
  {
    name: "Me",
    aka: "human in the loop",
    actor: "person",
    decides:
      "Whether an agent’s change ships. Later, changes that only move versions may ship without me.",
  },
];

const upgrade: { step: string; actor?: Actor; icon?: LucideIcon; numbers?: string; text: ReactNode }[] = [
  {
    step: "Security alert",
    icon: ShieldAlert,
    text: "Dependabot had six alerts open for version 2.10, the same three flaws in both projects.",
  },
  {
    step: "Sorting",
    actor: "script",
    text: (
      <>
        The first version with every fix was 4.0.0, a new major version, so this was a task for the
        agents. I started this run by hand, and the script started the next one itself (
        <Pull number={557} />).
      </>
    ),
  },
  {
    step: "Worker",
    actor: "agent",
    numbers: "13 min 49 s, $1.20",
    text: (
      <>
        It moved both projects to 4.1.6 and opened <Pull number={553} />. The new version needs Python
        3.11.5, and both projects still allowed 3.11.0. The worker raised that minimum, corrected the
        setup guide, and wrote in the pull request: “Please look at the Python floor.”
      </>
    ),
  },
  {
    step: "Checks and tests",
    actor: "script",
    numbers: "5 min 16 s",
    text: "All passed, among them 4,340 backend tests, 563 for the other project and 33 in a browser.",
  },
  {
    step: "Reviewer",
    actor: "agent",
    numbers: "1 min 41 s, $0.56",
    text: "It compared the old and the new package, found no breaking change that affects our code, and approved.",
  },
  {
    step: "I decide",
    actor: "person",
    text: "The pull request was left to me, because agents may not merge anything yet and this one also changed the setup guide. I merged it two hours later.",
  },
  {
    step: "Production",
    icon: Globe,
    numbers: "6 min 4 s",
    text: "Railway built the Docker image, the new version went live, and GitHub closed all six alerts.",
  },
];

const sources = [
  {
    href: "https://addyosmani.com/blog/software-factories/",
    title: "Software Factories, Light and Dark",
    author: "Addy Osmani, who has since joined Anthropic",
  },
  {
    href: "https://www.danshapiro.com/blog/2026/01/the-five-levels-from-spicy-autocomplete-to-the-software-factory/",
    title: "The Five Levels: from Spicy Autocomplete to the Dark Factory",
    author: "Dan Shapiro, CEO of Glowforge",
  },
  {
    href: "https://newsletter.pragmaticengineer.com/p/what-is-a-software-factory",
    title: "What’s a “software factory” anyway?",
    author: "Gergely Orosz, The Pragmatic Engineer (partly behind a paywall)",
  },
  {
    href: "https://www.anthropic.com/engineering/building-effective-agents",
    title: "Building effective agents",
    author: "Anthropic",
  },
  {
    href: "https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/approving-a-pull-request-with-required-reviews",
    title: "Approving a pull request with required reviews",
    author: "GitHub",
  },
];

/** Each width and theme has its own picture. The browser only loads the one that it shows. */
function ReviewPicture() {
  const layouts = [
    { name: "narrow", width: 412, height: 750, shown: "@xl:hidden" },
    { name: "wide", width: 640, height: 585, shown: "hidden @xl:block" },
  ];
  const themes = [
    { theme: "light", shown: "block dark:hidden" },
    { theme: "dark", shown: "hidden dark:block" },
  ];

  return (
    <figure className="@container mt-8 max-w-3xl">
      <div className="w-fit overflow-hidden rounded-2xl border">
        {layouts.map(({ name, width, height, shown }) => (
          <div key={name} className={shown}>
            {themes.map(({ theme, shown }) => (
              <img
                key={theme}
                src={`/images/software-factory/review-${name}-${theme}.webp`}
                width={width}
                height={height}
                loading="lazy"
                alt="On GitHub, the bot eesposito-reviewer approved the change on December 23, 2026. Its comment starts with “Nothing has to change”, lists four things it checked, and says what it did not check: it ran nothing, and it could not open the alerts."
                className={`h-auto max-w-full ${shown}`}
              />
            ))}
          </div>
        ))}
      </div>
      <figcaption className="mt-3 text-sm text-muted-foreground">
        The reviewer’s comment on <Pull number={553} />. By design it only reads: running the change
        could alter what it sees, and the tests have already passed.
      </figcaption>
    </figure>
  );
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mt-14">
      <h2 id={id} className="text-xl font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

export default function SoftwareFactoryPage() {
  return (
    <main className="mx-auto w-full max-w-5xl px-5 py-10 sm:px-8 sm:py-14">
      <Link to="/sernia-capital" className={`text-sm text-muted-foreground ${link}`}>
        Sernia Capital systems
      </Link>
      <header className="mt-8 max-w-3xl">
        <h1 className="text-balance text-3xl font-semibold tracking-tight sm:text-5xl">{page.title}</h1>
        <p className="mt-5 text-lg leading-8 text-muted-foreground">
          A software factory takes work from a queue and carries it to production with little help
          from people. Scripts and AI agents make the changes, and tests and reviews decide which ones
          ship. I run a small one that fixes security alerts in the packages this site depends on and
          errors in production, and works on GitHub issues that I give it.
        </p>
        <p className={`mt-4 ${prose}`}>There are two kinds of factories, and mine has both:</p>
        <ul className={`mt-2 space-y-2 ${prose}`}>
          <li>
            <strong className="font-semibold text-foreground">Dark factory</strong> (aka lights-out):
            nobody reads a change before it ships. The name comes from plants where robots work without
            light. Mine is for routine updates.
          </li>
          <li>
            <strong className="font-semibold text-foreground">Light factory</strong> (aka lit): a person
            reads every change before it ships. Mine is for changes that an AI agent writes.
          </li>
        </ul>
      </header>

      <Section id="flow-title" title="How a fix reaches production">
        <p className={`mt-2 max-w-3xl ${prose}`}>
          A trigger starts the work: a security alert, an error in production, or an issue that I pick.
          I can also start the worker by hand, with a few sentences.
        </p>
        <p className={`mb-6 mt-3 max-w-3xl ${prose}`}>
          A routine update takes the same steps every time, so a script does it. Its first batch, on
          December 22, 2026, fixed 32 alerts, about six in ten of those open (<Pull number={546} />),
          and I merged that one myself. A new major version can change how a package behaves, so an AI
          agent reads what changed and adapts the code if needed.
        </p>
        <SoftwareFactoryDiagram />
      </Section>

      <Section id="roles-title" title="Who decides what">
        <dl className="mt-4 max-w-3xl divide-y rounded-2xl border">
          {roles.map((role) => (
            <div key={role.name} className="grid gap-1 p-4 sm:grid-cols-[11rem_1fr] sm:gap-4">
              <dt className="text-sm font-semibold leading-6">
                <span className="flex items-center gap-2">
                  <ActorIcon actor={role.actor} />
                  {role.name}
                </span>
                <span className="block text-xs font-normal leading-5 text-muted-foreground">
                  aka {role.aka}
                </span>
              </dt>
              <dd className={prose}>{role.decides}</dd>
            </div>
          ))}
        </dl>
        <div className={`mt-4 max-w-3xl space-y-3 ${prose}`}>
          <p>
            The worker and the reviewer have separate GitHub accounts, because GitHub does not let
            authors approve their own pull requests. This is separation of duties, aka four-eyes or
            maker-checker. The reviewer also fixes nothing itself, because nobody would have reviewed
            the fix.
          </p>
          <p>
            Both agents read text that strangers wrote, such as a package’s code and changelog, and it
            could contain orders for them (prompt injection). So the limits are enforced outside the
            agents. GitHub refuses a bot’s merge without an approval, the script refuses changes to the
            files that steer the tests or the agents, and the agents’ containers hold no GitHub
            token. Each agent can run on Claude or on Codex, and a setting decides. In this repository, the
            worker’s container is at Anthropic (Claude Managed Agents) and the reviewer’s at OpenAI
            (Codex). A task can cost $8 at most, and each company stops at a monthly limit.
          </p>
          <p>
            The worker runs the app and the tests before it opens a pull request. When people can see the
            change, it adds marked pictures from before and after, on a phone and on a desktop. For its tests
            it has keys to a small test app with one made-up user, for pages that need a sign-in, and to an
            AI service. Another key lets it look up the documentation of software libraries.
          </p>
          <p>
            These keys are in 1Password, apart from the ones I develop with, and only the factory uses them.
            The worker never sees a real one. It is added outside the worker’s container, on the way to the
            service it belongs to. If a stranger’s text ever tricks the worker, these are the only keys it can
            misuse. The reviewer gets none.
          </p>
        </div>
      </Section>

      <Section id="errors-title" title="Errors in production">
        <div className={`mt-2 max-w-3xl space-y-3 ${prose}`}>
          <p>
            Twice a day, a script looks for new errors in Logfire, which records what happens in
            production. It gives the worker all that are not settled yet, 20 at most, and the worker decides
            which matter most, starting with harm. The worker looks for the cause and fixes it, with up
            to three small fixes in one pull request. If nobody has to act, or the facts fit several causes, it
            says so and does not guess.
          </p>
          <p>
            Every decision goes into one GitHub issue, with a short reason. The script reads that issue before
            the next run, so it is the factory’s memory. A settled error is left alone until it comes back.
          </p>
          <p>
            The worker gets only facts: the type of the error, the line of code, the route or the job,
            and how often it happened. The message stays in Logfire. It can hold private data, such as
            a tenant’s text, or a stranger’s orders for an AI, and the worker writes to a public
            repository.
          </p>
          <p>
            A fix can miss the cause. If the error happens again in code that has the fix, the worker
            gets a second try. If that does not stop it either, it comes to me.
          </p>
          <p>
            The first two errors, on December 24 and 25, had already been fixed by then. The worker named
            the change that did it and stopped, in under two minutes each, for $0.38 and $0.24.
          </p>
        </div>
      </Section>

      <Section id="issues-title" title="Issues that I pick">
        <p className={`mt-2 max-w-3xl ${prose}`}>
          I can also give the worker a GitHub issue, by adding the label “factory” to it, even from my
          phone. A script checks that I wrote the issue and that I added the label. A stranger’s issue
          could contain orders for the agent, so it never becomes a task this way. The change then takes
          the same path as any other, and I read it before it ships.
        </p>
      </Section>

      <Section id="help-title" title="When it needs me">
        <div className={`mt-2 max-w-3xl space-y-3 ${prose}`}>
          <p>
            Whatever waits for me is assigned to me on GitHub, which can reach my phone. Usually that is a
            pull request. If the factory gets stuck without one, it opens an issue that says what went wrong.
            I answer with a comment that starts with “retry”, and the agents try again with what I wrote.
          </p>
          <p>
            Once a week, another AI agent reads what I said about the pull requests and proposes tests, checks
            and rules, so that I do not have to say the same thing twice. I read those before they count, too.
          </p>
        </div>
      </Section>

      <Section id="upgrade-title" title="One real upgrade">
        <p className={`mt-2 max-w-3xl ${prose}`}>
          <code>soupsieve</code> finds HTML elements by CSS selector for Beautiful Soup, and two Python
          projects in the repository use it. On December 23, its upgrade took the factory 21 minutes and
          cost $1.76.
        </p>
        <ol className="mt-5 max-w-3xl">
          {upgrade.map(({ step, actor, icon: Icon, numbers, text }) => (
            <li key={step} className="group relative flex gap-4 pb-6 last:pb-0">
              <span
                aria-hidden="true"
                className="absolute bottom-0 left-4 top-8 w-px bg-border group-last:hidden"
              />
              <span className="flex size-8 shrink-0 items-center justify-center rounded-full border">
                {actor && <ActorIcon actor={actor} />}
                {Icon && <Icon aria-hidden="true" className="size-4 text-muted-foreground" />}
              </span>
              <div className="pt-1">
                <h3 className="text-sm font-semibold leading-6">
                  {step}
                  {numbers && (
                    <span className="ml-2 font-normal tabular-nums text-muted-foreground">{numbers}</span>
                  )}
                </h3>
                <p className={prose}>{text}</p>
              </div>
            </li>
          ))}
        </ol>
        <ReviewPicture />
      </Section>

      <Section id="sources-title" title="Sources">
        <ul className="mt-4 max-w-3xl space-y-2">
          {sources.map((source) => (
            <li key={source.href} className={prose}>
              <a
                href={source.href}
                target="_blank"
                rel="noopener noreferrer"
                className={`font-medium text-foreground ${link}`}
              >
                {source.title}
              </a>
              , {source.author}
            </li>
          ))}
        </ul>
      </Section>

      <footer className="mt-12 flex flex-wrap items-center gap-x-6 gap-y-3 border-t pt-7 text-sm">
        <a
          href={FACTORY}
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-2 ${link}`}
        >
          Read the code <ExternalLink aria-hidden="true" className="size-4" />
        </a>
        <a
          href={`${FACTORY}/blob/main/docs/dependency_factory.md`}
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-2 ${link}`}
        >
          Read the rules for routine updates <ExternalLink aria-hidden="true" className="size-4" />
        </a>
        <a
          href={`${FACTORY}/blob/main/docs/logfire_investigate.md`}
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-2 ${link}`}
        >
          Read how errors are picked <ExternalLink aria-hidden="true" className="size-4" />
        </a>
        <a
          href={`${FACTORY}/blob/main/docs/issue_task.md`}
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-2 ${link}`}
        >
          Read how an issue becomes a task <ExternalLink aria-hidden="true" className="size-4" />
        </a>
        <a
          href={`${FACTORY}/blob/main/docs/factory_agent.md`}
          target="_blank"
          rel="noopener noreferrer"
          className={`inline-flex items-center gap-2 ${link}`}
        >
          Read what the agents may do <ExternalLink aria-hidden="true" className="size-4" />
        </a>
      </footer>
    </main>
  );
}
