# GLaDOS modules

Modules for [GLaDOS](https://github.com/vibribbonee/ha-glados), the Home Assistant voice
assistant. Install them from her page: **GLaDOS → Modules → Marketplace**. This
repository is in her default list.

| Module | What it does | Needs |
|---|---|---|
| **Trains** | Which train to catch, a heads-up and "leave now" with live delays; replacement buses in the briefing. | A railway integration with departure sensors (Nederlandse Spoorwegen, NMBS, Deutsche Bahn, …). |
| **Parcels** | "Any parcels?", and how many come today in the morning briefing. | A parcel tracking integration (17TRACK, Parcel App, PostNL, …). |
| **Label printer** | "Print a label that says Spices", "print today's date and Soup". | [Brother Network Label Printer](https://github.com/vibribbonee/ha-brother-label-printer) and a PT-E550W or QL-710W. |
| **Letterbox** | Says when post comes; answers "any post today?"; mentions it at bedtime. | A sensor on the letterbox: a binary sensor named letterbox, mailbox, mail, post, brievenbus or Briefkasten, or labelled `letterbox`. |
| **3D printer** | Says when a print finishes, fails or pauses (to your phone when nobody hears it); answers "how's the print?"; mentions a print still running at bedtime. | A printer integration with a status sensor: OctoPrint, Bambu Lab, PrusaLink, Moonraker, and others. |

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
