# Research brief

- [C1] **Verified** The fictional harbor report lists twelve inspections in June.
- [C2] **Unsupported** Inspections reduced closures at the fictional harbor.
- [C3] **Unverified** The harbor may have tested a second inspection method.

## Evidence register

```json
[
  {
    "id": "C1",
    "claim": "The fictional harbor report lists twelve inspections in June.",
    "urls": ["https://harbor.example/report/june#inspections", "http://records.example/ledger?q=June%20inspections"],
    "evidence_type": "administrative report and inspection ledger",
    "uncertainty": "Both sources cover the same month and may rely on the same records.",
    "verification_status": "verified"
  },
  {
    "id": "C2",
    "claim": "Inspections reduced closures at the fictional harbor.",
    "urls": [],
    "evidence_type": "none",
    "uncertainty": "No closure records or comparison data were found.",
    "verification_status": "unsupported"
  },
  {
    "id": "C3",
    "claim": "The harbor may have tested a second inspection method.",
    "urls": ["https://harbor.example/minutes"],
    "evidence_type": "meeting minutes",
    "uncertainty": "The minutes mention a proposal. Its use in a trial remains unclear.",
    "verification_status": "unverified"
  }
]
```
