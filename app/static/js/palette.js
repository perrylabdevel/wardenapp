/**
 * Quick search, as the rest of the app still imports it.
 *
 * The palette used to be one file that knew about workspaces, commands and
 * people by name. It is now a component that knows about none of them
 * (`quick-search/palette.js`) plus a registry of providers, one per kind of
 * result — which is what makes "we should also be able to look up X" a file
 * rather than a rewrite.
 *
 * This module is the seam. Importing it registers the three providers that
 * shipped with it, so a caller that wants quick search gets quick search. Two
 * palettes on adjacent shortcuts would be worse than either alone, so the old
 * one is gone rather than kept beside the new one.
 */

import "./quick-search/providers/navigation.js";
import "./quick-search/providers/commands.js";
import "./quick-search/providers/people.js";
import "./quick-search/providers/jobs.js";

export { registerCommands } from "./quick-search/providers/commands.js";
export { close, isOpen, openPalette } from "./quick-search/palette.js";
export { initQuickSearch as initPalette } from "./quick-search/palette.js";
