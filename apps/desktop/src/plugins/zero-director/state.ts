import { atom } from 'nanostores'

/** The Agent page's TV is a per-window view choice: opening it starts the studio, closing it
 *  stops the studio (not merely hides a window). In-memory only; a fresh window starts with the
 *  TV off and no backend running. */
export const $directorTvOpen = atom(false)
