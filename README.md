# GLaDOS modules

Modules for [GLaDOS](https://github.com/vibribbonee/ha-glados), the Home Assistant voice
assistant. Install them from her page: **GLaDOS → Modules → Marketplace**. This
repository is in her default list.

| Module | What it does | Needs |
|---|---|---|
| **Trains** | Which train to catch, a heads-up and when to leave, with live delays; replacement buses in the briefing. | A railway integration with departure sensors (NS, NMBS, Deutsche Bahn, …). |
| **Buses** | "When's the next bus?", and when to leave for it. | Public transport departure sensors. |
| **Parcels** | "Any parcels?", and how many come today in the morning briefing. | A parcel tracking integration (17TRACK, Parcel App, PostNL, …). |
| **Letterbox** | Says when post comes; "any post today?". | A sensor on the letterbox. |
| **Shopping** | At a shop with things on the shopping list: the list on your phone. | A to-do list, zones for your shops, the app on your phone. |
| **Bins** | Which bin goes out tomorrow, the evening before; "which bin is it this week?". | A waste collection integration, or a bin calendar. |
| **Weather warnings** | Orange and red warnings said once, with when; in the briefing. | Meteoalarm, DWD, NWS or a similar integration. |
| **Energy** | The cheapest hours for the washing machine; a good moment when the sun is strong. | Hourly energy prices (Nord Pool, Tibber, ENTSO-e, …) or solar power. |
| **Car** | Battery, range, charging, locked or not; a low battery at bedtime. | A car integration (Tesla, Kia/Hyundai, BMW, …). |
| **Vacuum** | "Start the vacuum", "where is it?"; an error said; an offer to clean when everyone is out. | A robot vacuum. |
| **Doorbell** | "Someone is at the front door" in the rooms where people are; who it is, with a camera and an AI task. | A doorbell event or sensor. |
| **Pets** | "I fed the cat", "has the cat been fed?"; a reminder when a feeding is missed. | Pet names in its settings, or a feeder. |
| **Routines** | "Movie night", "start dinner": your scripts, scenes and automations by name. | Scripts, scenes or automations labelled routine (or picked). |
| **Focus** | "Focus for 25 minutes": that room stays quiet, then "Focus time is over". Optional timer lights: green, a hard cut to amber near the end, red when time is up. | Nothing; a colour light for the timer lights. |
| **Music** | "Play some jazz", "play my favourites", on the speaker in your room. | Music Assistant. |
| **Bed warmer** | A warm bed before bedtime, off on a timer; skipped on warm nights, with the air conditioning offered; "warm my bed". | An electric blanket or heated mattress on a smart plug. |
| **Guests** | "We have guests": the guest WiFi on, polite about the residents' private things. | Nothing (a guest WiFi switch does more). |
| **Appliances** | "The washing machine is done", with how long it ran. | A smart plug that measures power. |
| **Welcome light** | Coming home in the dark: a dim, warm light already on in your room. | Lights. |
| **Person profiles** | Bedtimes, wake-up times and preferred temperatures from Person Profiles, also when not shared on the person; "what can I cook for Alex?". | Person Profiles. |
| **Plants** | A thirsty plant, said in its room; a push in the evening. | Soil moisture sensors or the Plant integration. |
| **Label printer** | "Print a label that says Spices". | [Brother Network Label Printer](https://github.com/vibribbonee/ha-brother-label-printer). |
| **Receipt printer** | "Print my day", "print the shopping list". | [Epson Receipt Printer](https://github.com/vibribbonee/ha-epson-receipt-printer). |
| **3D printer** | Says when a print finishes, fails or pauses; "how's the print?". | A printer integration (OctoPrint, Bambu Lab, PrusaLink, …). |

Each one is offered only when what it needs is in the house, has its own switch, and
its own settings on her page when it has any. Needs GLaDOS 0.39.0 or newer.

## Adding a module

A pull request with a folder in `glados_modules/`: a `glados_module.json` and an
`__init__.py`. How to write one:
[docs/ADDONS.md](https://github.com/vibribbonee/ha-glados/blob/main/docs/ADDONS.md).

The rules are GLaDOS's own:

- **Any household.** Find things by name, label, device class or integration, never a
  fixed entity id. Several of anything must work.
- **Optional.** Missing what it reads: not offered, never an error.
- **Facts, not instructions.** A tool returns plain data; she phrases it.
- **Ask before acting.** Nothing switches on or rings from a guess.
- **Original lines only.** Nothing from the Portal games or any other work.

Test with `./test.sh`, which runs `tests/` in a
[ha-glados](https://github.com/vibribbonee/ha-glados) checkout next to this folder.
Bump `version` in the module's `glados_module.json`; a GitHub release makes the update
appear on everyone's page.
