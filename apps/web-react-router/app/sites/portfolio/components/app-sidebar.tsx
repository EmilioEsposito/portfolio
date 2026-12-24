"use client";

import { Link, useLocation } from "react-router";
import {
  Home,
  Settings,
  FlaskConical,
  Calendar,
  Inbox,
  Search,
  ChevronLeft,
  Menu,
  Moon,
  Building,
  Sun,
  Bot,
  ClipboardCheck,
  Factory,
  LogIn,
  Siren,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useSidebar } from "~/components/ui/sidebar";
import { Button } from "~/components/ui/button";
import { useEffect, useState } from "react";
import { useIsMobile } from "~/hooks/use-mobile";
import { useTheme } from "next-themes";
import { cn } from "~/lib/utils";
import { Switch } from "~/components/ui/switch";
import { Label } from "~/components/ui/label";
import { TEAM_HOME_URL } from "~/sites/site";

import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarHeader,
} from "~/components/ui/sidebar";

type BaseSidebarItem = {
  title: string;
  icon: LucideIcon;
  onClick: (e: React.MouseEvent) => void;
};

type NavigationItem = BaseSidebarItem & {
  type: "navigation";
  url: string;
};

type ActionItem = BaseSidebarItem & {
  type: "action";
};

type SidebarItem = NavigationItem | ActionItem;

type SidebarSection = {
  label: string;
  items: SidebarItem[];
};

export function AppSidebar() {
  const { toggleSidebar, state } = useSidebar();
  // The theme on screen: the visitor's choice, or the system's until they make one.
  const { resolvedTheme, setTheme } = useTheme();
  const isMobile = useIsMobile();
  const [mounted, setMounted] = useState(false);

  // useEffect only runs on the client, so now we can safely show the UI
  useEffect(() => {
    setMounted(true);
  }, []);

  const toggleSidebarIfMobile = () => {
    if (isMobile) {
      toggleSidebar();
    }
  };

  const sidebarSections: SidebarSection[] = [
    {
      label: "About",
      items: [
        {
          type: "navigation",
          title: "Home",
          url: "/",
          icon: Home,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "Schedule Meeting",
          url: "/calendly",
          icon: Calendar,
          onClick: toggleSidebarIfMobile,
        },
      ],
    },
    {
      label: "Sernia Capital",
      items: [
        {
          type: "navigation",
          title: "Sernia Capital systems",
          url: "/sernia-capital",
          icon: Building,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "Sernia AI general agent",
          url: "/systems/sernia-ai",
          icon: Bot,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "Zillow Leads Agent",
          url: "/systems/leasing-leads",
          icon: Inbox,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "Leasing agent evals",
          url: "/systems/leasing-evals",
          icon: ClipboardCheck,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "Emergency SMS routing",
          url: "/systems/emergency-routing",
          icon: Siren,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "Software factory",
          url: "/systems/software-factory",
          icon: Factory,
          onClick: toggleSidebarIfMobile,
        },
        {
          // The team's signed-in pages live on serniacapital.com.
          type: "navigation",
          title: "Team sign-in",
          url: TEAM_HOME_URL,
          icon: LogIn,
          onClick: toggleSidebarIfMobile,
        },
      ],
    },
    {
      label: "Sernia Ventures",
      items: [
        {
          type: "navigation",
          title: "Products",
          url: "/#sernia-ventures",
          icon: Building,
          onClick: toggleSidebarIfMobile,
        },
      ],
    },
    {
      label: "Technical",
      items: [
        {
          type: "navigation",
          title: "Tools & workflow",
          url: "/tools-and-workflow",
          icon: Settings,
          onClick: toggleSidebarIfMobile,
        },
        {
          type: "navigation",
          title: "API Docs",
          url: "/api/docs",
          icon: FlaskConical,
          onClick: toggleSidebarIfMobile,
        },
      ],
    },
    {
      label: "Settings",
      items: [
        {
          type: "action",
          title: "toggle-theme",
          icon: !mounted ? Moon : resolvedTheme === "dark" ? Moon : Sun,
          onClick: () => {}, // We'll handle the click in the custom render below
        },
      ],
    },
  ];

  // Prevent hydration mismatch by not rendering the sidebar until mounted
  if (!mounted) {
    return null;
  }

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader className="flex justify-end border-b border-sidebar-border">
        <Button variant="ghost" onClick={toggleSidebar} className="h-8 w-8 p-2">
          <Menu className="h-4 w-4" />
          <span className="sr-only">Toggle sidebar</span>
        </Button>
      </SidebarHeader>
      <SidebarContent>
        {sidebarSections.map((section) => (
          <SidebarGroup key={section.label}>
            <SidebarGroupLabel>{section.label}</SidebarGroupLabel>
            <SidebarGroupContent>
              <SidebarMenu>
                {section.items.map((item) =>
                  item.title === "toggle-theme" ? (
                    // Only render theme toggle when expanded
                    state === "expanded" && (
                      <SidebarMenuItem key={item.title}>
                        <div className="flex w-full items-center justify-between px-3 py-2">
                          <div className="flex items-center gap-2">
                            <item.icon className="h-4 w-4" />
                            <Label htmlFor="dark-mode">Light/Dark mode </Label>
                          </div>
                          <Switch
                            id="dark-mode"
                            checked={resolvedTheme === "dark"}
                            onCheckedChange={(checked) =>
                              setTheme(checked ? "dark" : "light")
                            }
                          />
                        </div>
                      </SidebarMenuItem>
                    )
                  ) : (
                    // All other items
                    <SidebarMenuItem key={item.title}>
                      <SidebarMenuButton asChild tooltip={item.title}>
                        {item.type === "navigation" ? (
                          // A plain anchor for API routes (through the proxy) and other sites.
                          item.url.startsWith("/api") || /^https?:\/\//.test(item.url) ? (
                            <a href={item.url} onClick={item.onClick}>
                              <item.icon />
                              <span>{item.title}</span>
                            </a>
                          ) : (
                            <Link to={item.url} onClick={item.onClick}>
                              <item.icon />
                              <span>{item.title}</span>
                            </Link>
                          )
                        ) : (
                          <button
                            onClick={item.onClick}
                            className="flex w-full"
                          >
                            <item.icon />
                            <span>{item.title}</span>
                          </button>
                        )}
                      </SidebarMenuButton>
                    </SidebarMenuItem>
                  ),
                )}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        ))}
      </SidebarContent>
    </Sidebar>
  );
}
