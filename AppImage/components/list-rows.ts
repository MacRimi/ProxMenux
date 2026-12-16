// The row style shared by the lists of the Monitor, taken from the VM and LXC
// list: a background a little lighter than the card, lighter still under the
// pointer for a row that opens something, and a translucent track for bars.
// Kept here, among the components, so Tailwind sees the classes.
export const LIST_ROW_BG = "bg-[color:color-mix(in_oklab,var(--card)_93%,var(--muted-foreground))]"
export const LIST_ROW_HOVER = "hover:bg-[color:color-mix(in_oklab,var(--card)_88%,var(--muted-foreground))]"
export const LIST_TRACK = "bg-[color:color-mix(in_oklab,var(--muted-foreground)_15%,transparent)]"
// A row that opens nothing: the background of the card, with a border.
export const LIST_ROW_STATIC = "border border-border bg-card"
