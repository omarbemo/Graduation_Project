"""What the report says about turning a resource off or moving it: the words, not the layout.

`report` draws them. Paths, setting names and library names are the customer's, so each
goes through `printable`.
"""
from typing import NamedTuple

from optimizer.calculator import finding_texts
from optimizer.decision import printable
from optimizer.models import Finding, ReviewItem, ReviewResult

MOST_LISTED = 15                    # warnings or settings; results.json keeps them all

# Sentences of the calculator's assumptions that get a place of their own here.
STILL_COSTS = "the disks and IP addresses still cost money until they are deleted"
DEALLOCATE = "the VM must be stopped and deallocated, not only stopped from inside"
ONLY_APP = "only this app was checked; whatever else runs on the VM is not known"
BY_HAND = "the code must be changed by hand"

ACCESS = {
    "function": "Every caller needs a key, so today's users are refused until they have one.",
    "anonymous": "Anyone who knows the address can call the app, so it must check its users "
                 "itself.",
}
STEPS = {
    "VERIFY_REPOSITORY": "Check that the repository still holds the code that was checked.",
    "CREATE_PULL_REQUEST": "Open a pull request with the new and changed files.",
    "ISOLATED_BUILD_AND_TEST": "Build and test the app away from production, without any "
                               "secrets.",
    "VERIFY_APPROVED_COMMIT": "Confirm that the approved code is the code that was tested.",
    "VALIDATE_CONFIGURATION": "Check that every required setting has a value.",
    "PROVISION_FLEX_APP": "Create the Function app {app} ({instanceMemoryMB} MB, Flex "
                          "Consumption) in {region}. First check that the name is free, the "
                          "Python version is supported, and storage, identity and network "
                          "access are ready.",
    "BIND_APP_SETTINGS": "Give the app its settings. Passwords and keys are filled in from a "
                         "secure store, never from this file.",
    "DEPLOY_APPROVED_APPLICATION": "Deploy the whole approved app. Azure builds it.",
    "VERIFY_PILOT": "Try the new app while the VM still serves users: its requests and "
                    "answers, who is let in, the services it calls, its speed, what it "
                    "really costs, and that you can go back.",
    "SWITCH_TRAFFIC": "Send users to the new app. To undo, send them back to the VM.",
    "MONITOR": "Watch the app. If something is wrong, send users back to the VM.",
    "DEALLOCATE_VM": "Turn the VM off (stop and deallocate it). To undo, start the VM and "
                     "check it before you send users back.",
}


class Block(NamedTuple):
    style: str              # "heading", "text", "item", "step", or "lead": kept with the next
    text: str
    alert: str = ""                 # what must not be missed, kept with the text


def told_elsewhere(result: ReviewResult) -> set[str]:
    """Assumptions of the chosen option that the blocks below say in their own place."""
    chosen = result.chosen
    if not chosen:
        return set()
    if chosen.action == "shutdown":
        return {STILL_COSTS, DEALLOCATE}
    if result.move:
        return {ONLY_APP, *finding_texts(result.scan.warnings)}
    if chosen.id.startswith("vm:"):
        return {BY_HAND}
    return set()


def change_blocks(result: ReviewResult) -> list[Block]:
    """What a reader must know about the chosen change, beyond its cost and reasons."""
    if not result.chosen:           # nothing was confirmed, whatever was looked at
        return []
    if result.chosen.action == "shutdown":
        return _shutdown(result.item)
    if result.move:
        return _to_functions(result)
    if result.chosen.id.startswith("vm:"):
        return [Block("heading", "Moving to a VM"),
                Block("text", "The code must be changed by hand. No files were written for "
                              "this move.")]
    return []


def _shutdown(item: ReviewItem) -> list[Block]:
    return [
        Block("heading", "Turning it off"),
        Block("text", f"The load was measured for {round(item.hours_of_data / 24, 1):g} days. "
                      "Work that runs once a month may not show in them."),
        Block("text", "Stop the VM in the Azure portal, so that it is deallocated. Shutting it "
                      "down from inside the VM is not enough: Azure keeps charging for it."),
        Block("text", "The disks and IP addresses still cost money until they are deleted."),
        Block("text", "To turn it back on, open the VM in the Azure portal and press Start."),
    ]


def _to_functions(result: ReviewResult) -> list[Block]:
    item, scan, move = result.item, result.scan, result.move
    count = len(scan.files)
    blocks = [
        Block("heading", "What was checked in the code"),
        Block("text", printable(
            item, "A first scan read the code, without running it, for what would stop the app "
              "on Azure Functions. The model then read the app's code "
              f"({count} file{'' if count == 1 else 's'}, starting at {scan.entry}). "
              "Neither found anything that stops the move.")),
        Block("text", "Nobody ran the app, so it must be built and tested before it is used."),
    ]
    if scan.warnings:
        blocks.append(Block("heading", "Warnings from the code"))
        blocks += [Block("item", printable(item, f"{w.what}{_place(w)}"))
                   for w in scan.warnings[:MOST_LISTED]]
        if len(scan.warnings) > MOST_LISTED:
            blocks.append(Block("text", f"and {len(scan.warnings) - MOST_LISTED} more"))

    blocks.append(Block("heading", "Settings to fill in"))
    names = [printable(item, s.name) for s in scan.settings]
    if names:
        listed = ", ".join(names[:MOST_LISTED])
        if len(names) > MOST_LISTED:
            listed += f", and {len(names) - MOST_LISTED} more"
        blocks += [Block("lead", "The code reads these settings. Their values are not in this "
                                 "report and must be entered before the app is used:"),
                   Block("text", listed)]
    else:
        blocks.append(Block("text", "No settings were found in the code."))

    blocks += [Block("heading", "Who can open the app"), Block("text", ACCESS[move.auth]),
               Block("heading", "Steps")]
    for number, step in enumerate(move.plan["steps"], 1):
        words = STEPS[step["id"]].format(**step["parameters"])
        if step["requiresApproval"]:
            words += " Needs approval."
        alert = ("Only this app was checked. Whatever else runs on the VM is not known."
                 if step["id"] == "DEALLOCATE_VM" else "")
        blocks.append(Block("step", printable(item, f"{number}. {words}"), alert))
    blocks += [
        Block("text", "If a step fails, stop and have a person look at it."),
        Block("heading", "The files"),
        Block("text", printable(
            item, f"The files are in the folder moves/{move.name}/: the new and changed code, "
              "the list of settings, the steps, and a ZIP of these. Your own code was not "
              "changed.")),
    ]
    return blocks


def _place(finding: Finding) -> str:
    place = finding.path + (f", line {finding.line}" if finding.line else "")
    return f" ({place})" if place else ""
