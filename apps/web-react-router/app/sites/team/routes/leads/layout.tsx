import { Link, Outlet, useLocation } from "react-router";

import { useSidebar } from "~/components/ui/sidebar";
import { cn } from "~/lib/utils";
import { isListingPage, LISTING_PAGES } from "~/sites/team/lib/team-sections";

export default function ListingsLayout() {
  const { pathname } = useLocation();
  const { state, isMobile } = useSidebar();
  return (
    <div className="mx-auto w-full max-w-7xl px-4 py-5 sm:px-8 sm:py-8">
      {/* The section links live in the sidebar whenever it is visible. */}
      {(isMobile || state === "collapsed") && (
        <nav aria-label="Listings" className="-mx-2 mb-5 flex max-w-xl border-b">
          {LISTING_PAGES.map((page) => {
            const active = isListingPage(page.url, pathname);
            return (
              <Link
                key={page.url}
                to={page.url}
                aria-label={page.title}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex flex-1 flex-col items-center justify-center gap-1 border-b-2 py-2 text-xs font-medium focus-visible:ring-2",
                  active ? "border-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
                )}
              >
                <page.icon className="size-4" aria-hidden />
                {page.short}
              </Link>
            );
          })}
        </nav>
      )}
      <Outlet />
    </div>
  );
}
