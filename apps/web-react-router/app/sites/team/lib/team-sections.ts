import {
  Bot,
  BookOpen,
  Building2,
  CalendarClock,
  CalendarDays,
  Home,
  House,
  Inbox,
  LayoutList,
  ListChecks,
  MessagesSquare,
  Settings,
  Smartphone,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { isLeadsPath, LEADS_PATH } from "~/sites/team/lib/lead-inbox";

// The team's pages as the navigation and the team home list them. The paths
// are the backend's too (api/src/utils/team_links.py), so they do not change
// without it.

export type TeamSection = {
  title: string;
  /** One line on what the page is for, on the team home. */
  description: string;
  url: string;
  icon: LucideIcon;
  /** Shown only to the admin, as before the move. */
  adminOnly?: boolean;
};

export const TEAM_HOME: TeamSection = {
  title: "Team home",
  description: "Approvals, open tasks and every team page.",
  url: "/team",
  icon: Home,
};

export const TEAM_SECTIONS: TeamSection[] = [
  {
    title: "Tasks",
    description: "View your assignments and the team’s work in ClickUp and Quo.",
    url: "/team/tasks",
    icon: ListChecks,
  },
  {
    title: "Sernia AI",
    description: "Ask the general agent, and approve or reject what it asks to do.",
    url: "/team/chat",
    icon: Bot,
  },
  {
    title: "Knowledge",
    description: "Find team documents, playbooks and reports from the inbox.",
    url: "/team/knowledge",
    icon: BookOpen,
  },
  {
    title: "Listings",
    description: "Review leads, manage rental units and bookings, and set up the AI lead agent.",
    url: "/team/leads",
    icon: Building2,
  },
  {
    title: "Message tenants",
    description: "Text a group of tenants, chosen by building, unit or lease.",
    url: "/team/tenants",
    icon: MessagesSquare,
  },
  {
    title: "Scheduler",
    description: "See, run and remove scheduled jobs.",
    url: "/team/scheduler",
    icon: CalendarClock,
  },
  {
    title: "General agent settings",
    description: "Sernia AI's triggers, schedule and model.",
    url: "/team/settings",
    icon: Settings,
    adminOnly: true,
  },
  {
    title: "Push devices",
    description: "See which team members have registered for notifications.",
    url: "/team/push-devices",
    icon: Smartphone,
    adminOnly: true,
  },
  {
    title: "All conversations",
    description: "Every Sernia AI conversation in one table.",
    url: "/team/admin",
    icon: LayoutList,
    adminOnly: true,
  },
];

/** One set of destinations for the sidebar and compact navigation. */
export const LISTING_PAGES = [
  { url: "/team/leads", title: "Lead inbox", short: "Inbox", icon: Inbox },
  { url: "/team/leads/listings", title: "Rental units", short: "Units", icon: House },
  { url: "/team/leads/settings", title: "AI lead agent", short: "AI agent", icon: Bot },
  { url: "/team/leads/bookings", title: "Bookings", short: "Bookings", icon: CalendarDays },
  { url: "/team/leads/overview", title: "Leasing handbook", short: "Handbook", icon: Workflow },
] as const;

export function isListingPage(url: string, pathname: string): boolean {
  return url === LEADS_PATH ? isLeadsPath(pathname) : pathname.replace(/\/+$/, "") === url;
}

/** The sections a user sees: every one, less the admin's unless they are the admin. */
export function visibleSections(admin: boolean): TeamSection[] {
  return TEAM_SECTIONS.filter((section) => admin || !section.adminOnly);
}

/** Whether a section is the current page or the page holds it: /team/leads for /team/leads/bookings. */
export function isCurrentSection(section: TeamSection, pathname: string): boolean {
  const path = pathname.replace(/\/+$/, "").toLowerCase() || "/";
  if (section.url === TEAM_HOME.url) return path === section.url;
  return path === section.url || path.startsWith(`${section.url}/`);
}
