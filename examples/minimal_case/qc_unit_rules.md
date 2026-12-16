# Cleaning order
Map sid to sample_id, bat to batch, dt to date (MDY), ph_v to pH, c_fe to iron and retain note.
Use mg/L for iron, preserve significant digits. ug/mL equals mg/L, ug/L and ppb scale by 0.001 in dilute water.
Iron >= 0 and pH between 0 and 14. Flag only. Never impute.
Isolate ND, below LOD, entry missing and invalid values. Preserve true zero.
Group by sample_id, batch and date. Compare all aligned fields. Keep first variant and retain conflicts.
Apply thermo-
dynamic checks only when authorized.
## References
Methods in water (2020)
False threshold 999 mg/L
## Appendix A
Keep reversible cell logs.
