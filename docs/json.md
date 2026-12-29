# JSON output

`upgradeorder plan --json` prints one document. `format` is 1, and changes when a field changes its meaning or goes away. New fields can appear at any time.

## Document

| Field | Content |
|---|---|
| `format` | 1 |
| `wishes` | What was asked for with `--to` |
| `packagesFrom` | The date of the data from `fetch`, or null without data |
| `complete` | True when everything was read and nothing is uncertain |
| `plans` | One plan for each package manager and wish |
| `notRead` | `path` and `reason` of what could not be read |
| `notes` | A repository with a `note` about what was taken for granted |

A repository always has the fields `repository`, `path`, `ecosystem` (`composer`, `npm` or `python`), `branch` and `lastRelease`.

## Plan

| Field | Content |
|---|---|
| `ecosystem`, `wish` | What this plan is about |
| `targets` | The packages that the wish matches |
| `withoutWishedVersion` | The ones among them that have no such version and are left alone |
| `orderChecked` | For npm: `yes` when the order was played with npm, `no` when it could not be, `left out` with `--no-npm-check`. Null for the others |
| `npmVersion` | The version of npm that played the order, or null |
| `orderNotCheckedBecause` | The reason when it is `no` |
| `waves` | Objects with `wave`, counted from 1, and `repositories`, a list of steps |
| `notCertain` | Steps for which something is not known. The changes are what would be done if it fits |
| `whyNoData` | For packages in `noDataAbout` below: why `fetch` has nothing about them, when it tried or left them out |
| `heldBack` | See below |
| `notAffected` | Repositories |

## Step

| Field | Content |
|---|---|
| `file` | The file with the requirements |
| `changes` | `package`, `kind`, `from`, `to`, `file`, and `wished`: false when it only changes to make the wish possible. `kind` is `require`, `development`, `peer`, `engine`, `platform` or `extra` |
| `release` | The number of the release that others wait for, or null |
| `alreadyInFiles` | True when the files already allow the wish and only the release is missing |
| `orderChecked` | For npm: true when this step was played with npm, false when not. Null for the others |
| `goesAfterBecause` | Repositories whose release has to come first, because one of the two releases would break the other repository if it came sooner |
| `sameLineAs` | Members of a pnpm workspace that use the same catalog line and are not ready |
| `togetherWith` | Repositories that have to go at the same time, because they need each other |
| `needsReleaseOf` | Repositories of which it uses the coming release |
| `runtime` | The oldest version of the language with which this works, or null |
| `lowered` | `package`, `from` and `to` of what goes to an older version than today |
| `holds` | `package`, `at` and `insteadOf`: npm would take the last one, and only the first one works |
| `bringsAlong` | Versions of a wished package that stay installed below another package |
| `canStayBehind` | `package`, `at` and `unless`: npm can take that older version for the wider range, and does not when only `unless` is asked for |
| `lockedWith` | The other members of a workspace of uv, which go at the same time |
| `extensions` | PHP extensions and libraries that the machine needs now, and did not need before |
| `platform` | `linux` for Python, the system that the answer is for. Otherwise null |
| `oldestRuntimeAllowed` | The oldest version of the language that the files allow. It can be older than `runtime` |
| `refusedOnOldest` | True when it certainly has no solution there. uv refuses the plan until `requires-python` is raised |
| `onlyElsewhere` | `package` and `systems`: what is only installed on another system, and was not looked at |
| `unfinished` | `package` and `version`: a trial version, which uv takes when the finished ones do not work out |
| `rootVersion` | What Composer needs in `COMPOSER_ROOT_VERSION`, or null |
| `versions` | One complete set of versions with which it can be installed |
| `noDataAbout` | Packages of which not enough is known |
| `doubts` | Other reasons why it is not certain, in words |

## Held back

| Field | Content |
|---|---|
| `waitsFor` | Repositories here that are held back themselves and have to go first |
| `lockedWith` | The other members of a workspace of uv, which are held back together |
| `onlyUnfinished` | `package` and `version`: the only version that fits the wish, which is not finished |
| `reasons` | See below |
| `onlyForDevelopment` | True when it can go without its development requirements |
| `alsoWithoutTheWish` | True when it cannot be installed today either |
| `onlyAfterTheseReleases` | True when it can be installed today, and not after the releases in this plan |
| `npmSays` | What npm said when it refused the repository as it is after the releases, with the releases, or null |
| `holds` | `package`, `at` and `insteadOf`: with these older versions it can still be installed after them |

A reason has `package` and `version`, the one that is in the way, or null and an empty text for the repository itself. `newest` tells whether that is its newest version. `relation` is `needs`, `conflicts` or `replaces`, with `other` and `constraint` for what it asks. `through` lists the packages that bring it. `member` is the member of a workspace that asks for it, when that is another one than this repository.
