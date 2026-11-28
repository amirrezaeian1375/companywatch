# CompanyWatch

Is this company alive, according to the register itself?

Every company page on the UK companies register, published by Companies House,
carries the register's own one word answer in a labelled field: `Active`,
`Dissolved`, `Liquidation`, and when the company has died, the date it died on.
People check that field by hand, or pay a data vendor whose copy may be stale,
or trust a search snippet. A vendor copy is a copy: one operator, one refresh
schedule, no receipt.

CompanyWatch reads the register directly, under GenLayer consensus, and stores
what the register said: the status word verbatim, the printed date if there is
one, and the moment it was read.

## Live on studionet

Contract: `0xa297dA7e7333BE384A596BA6Bb50c39058500568`
Deploy transaction: `0x87d68fa60b3d8812107c80cee32d08e412c459045d2398fae8b89e4bffb5178c`, FINALIZED, three validators agree
Write transaction: `0xff22aee208681ab613a61d12f6c1b458e5501eca812bc2e0aae0baba163d1756`, FINALIZED, three validators agree on the identical result string
Explorer: https://explorer-studio.genlayer.com/address/0xa297dA7e7333BE384A596BA6Bb50c39058500568

One write settled all three demo companies against the live register. What the
chain stored, read back verbatim:

| id | register page | status | status line stored | date stored |
|---|---|---|---|---|
| C1 | /company/02202625 | ACTIVE | Active | |
| C2 | /company/00000006 | DISSOLVED | Dissolved | 10 July 2018 |
| C3 | /company/01122808 | INSOLVENCY | Liquidation | |

All three carry `state` SETTLED, `version` 1, an empty `reason`, and
`checked_at` 2026-11-28T23:13:29.480819Z. `is_active` answers true for C1 and
false for C2 and C3, which is the whole point: only a settled ACTIVE is alive.

The deployed code was read back out of the deploy receipt: 22,924 bytes of CRLF
on chain against 22,336 bytes of LF in the tested file, the only difference
being the final newline that the Studio paste drops. One earlier duplicate
deploy of the same code, `0xf8BD31b7b2D277d967e3461AC0e52cD61dA6D842`
(transaction `0xb5f51206af1f11d03b22ba6818d0e314d96c6f11613117d800157fa63e5db175`),
holds no records: the Studio session did not show it as deployed, so the
contract was deployed again before the demo ran. It is named here and cited
nowhere else.

## What it stores

One record per company page, ids `C1`, `C2`, capped at 2000. A write fetches
the page with a plain HTTP GET and reads the labelled field twice: once in code,
off the markup, and once by a model asked only to transcribe what the register
prints. The two readings must agree or nothing is stored. The code reading is
what gets kept, because it is the register's own bytes; the model reading is the
cross check, because a parse that quietly matched the wrong element would
otherwise look like a pass.

Four statuses, because the register's vocabulary reduces to four facts a caller
acts on:

| status | meaning |
|---|---|
| `ACTIVE` | the register says active, including `Active - Proposal to Strike Off`, which is still active today |
| `DISSOLVED` | dissolved or removed, with the printed date when the register prints one |
| `INSOLVENCY` | liquidation, administration, receivership or a voluntary arrangement: alive but not in its own hands |
| `OTHER` | any other status the register prints, stored verbatim and classified as none of the above |

A record that could not be read carries a reason from a published list and no
status at all, so a failure can never look like a pass. Re-checking the same url
refreshes the one record and bumps its version rather than forking it.

## Methods

| method | kind | what it does |
|---|---|---|
| `check(url)` | write | read one company page under consensus, return the record id |
| `check_all(urls)` | write | up to 20 pages in one transaction, each with its own consensus block; returns `C1:SETTLED,...` |
| `rules()` | view | hosts, vocabulary, reasons, limits |
| `count()` | view | number of records |
| `list_companies()` | view | id, url, state, status of the first 20 |
| `get_record(id)` | view | the whole record |
| `is_active(id)` | view | true only for a settled `ACTIVE` |

## What the validator does

It fetches the page again, re-reads the labelled field from its own bytes,
re-runs its own model reading, and certifies the leader only if state, status,
status line, date and reason all match, and only if the stored status line
appears in its own copy of the page. A validator that cannot read the page
returns False, except when the leader also could not and said so with the same
reason: two readers that failed the same way agree.

## Reproducing

```
pip install -r requirements.txt
python -m pytest tests/direct -q            # 45 passed
genvm-lint check contracts/companywatch.py  # Lint passed, 7 methods
```

No test reaches the network. Every page is a hermetic fixture shaped like the
real register pages this was built against, including the traps: a status word
inside a script block, the word `Dissolved` in navigation and filing history,
and compound statuses.

## Limits, stated plainly

* Only `find-and-update.company-information.service.gov.uk`, https, no port, no
  credentials, and only paths of the form `/company/<number>`.
* The status field is read as printed. Filing history, accounts and officers are
  not read, and no judgement is made about whether a status is stale, because
  the contract does not know today's date.
* A company the register has not recorded is a fetch failure, not a verdict.
* This is a report of what the register declares, not legal or financial advice.
