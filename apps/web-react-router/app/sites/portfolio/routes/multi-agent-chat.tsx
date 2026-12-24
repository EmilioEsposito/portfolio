import { redirect } from "react-router";

// The public agent demo was retired; keep existing links useful.
export function loader() {
  return redirect("/sernia-capital");
}
