# Test plan: three walks

## How to run one

1. In Terminal, go to the project folder and run `./start.command`.
2. Press **Load points**, pick the file from `tests/`, choose the variant and press **Calculate route**.
3. **Screenshot:** zoom the map so the whole blue route fits, zoom the browser with **Cmd −** until the route text fits, then **Cmd+Shift+4**, **Space**, click the window.
4. Save it in `screenshots/` under the name given.

Google Maps is compared only where nothing is spent at a stop (test 3): it cannot plan stays, waiting or opening hours.

Expected results come from running these files on 26 December 2026. Map data changes, so a few minutes of difference is normal.

## 1. Dnipro: a day built around the show

*The planetarium runs at 10:00 and at 17:00, with a university consultation in the middle of the day.*

**Shows off:** a choice between time windows. The app skips the morning session and builds the whole day so that it reaches the 17:00 one.

`1_dnipro.json`, 09:00 to 20:00, either variant. Screenshot: `1.png`.

**Expected:** station → Hloba Park → Diorama → consultation 12:08 → Botanical Garden → History Museum → planetarium 17:00 (after a short wait) → station 19:15. 22.2 km. МОСТ Сіті is dropped (not enough time).

## 2. Kyiv: one big sight or many, and everything that can go wrong

*Three hours in the Lavra, or more of the old town?*

**Shows off:** two variants giving two different days, and a reason for every place left out.

`2_kyiv.json`, 10:00 to 17:30.

| Variant | Expected | Screenshot |
|---|---|---|
| Priority | Golden Gate → St Sophia → St Andrew's → **Lavra, 3 hours** → Maidan 17:26; 11.0 km | `2a.png` |
| Maximum number | No Lavra: botanical garden → Golden Gate → St Sophia → St Andrew's → Volodymyrska Hill → Maidan 14:41; 5.8 km | `2b.png` |

Places that no variant can visit:

| Place | Set up as | Reason shown |
|---|---|---|
| Ранковий ярмарок | closes at 10:00, when the walk starts | closed hours |
| Екскурсія в театрі | 90 minutes, open for 60 | open for less time than you want to spend |
| Собачий острів | no footbridge | no walking way |

The other places missing from a route say “not enough time”.

**Also worth knowing:** on flat ground the priority variant would take Volodymyrska Hill instead of the Golden Gate. With the climbs counted, that plan no longer fits.

## 3. Hoverla: the app against Google Maps

*From the Zaroslyak base past the waterfalls to the highest summit in Ukraine.*

**Shows off:** real mountain trails, and walking times that follow Tobler's hiking function.

`3_hoverla_ridge.json`, 09:00 to 12:30, either variant. Screenshots: `3.png`, `3_google.png`.

| | App | Google Maps |
|---|---|---|
| Length | 3.8 km | 3.6 km |
| Walking time | 1 h 53 min | 1 h 25 min (776 m climb) |

The two paths look almost the same; the difference is mainly in the time.

## Known limits

- Height changes the times, not the choice of path.
- Height data is about 90 m coarse, so short flights of steps are smoothed out.
- A very large plan can hit the 30-second solver limit, and the app does not say so.
- A point is moved to the nearest mapped path (up to about 100 m), and that stretch is not counted.
- Fences, gates and missing pavements depend on what OpenStreetMap records.
