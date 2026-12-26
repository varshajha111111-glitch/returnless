# Ethics & Guardrails

1. **Synthetic data only** – seeded generator; labelled on every screen.
2. **No personal data** – no names, phones, addresses or pincodes in any prompt.
3. **Fairness** – gender, religion, caste, region and pincode are excluded; group-fairness audit required before any pilot.
4. **Suggestions only** – agents draft and explain; people decide what to do. Nothing is sent, changed or penalised automatically.
5. **Explainable** – risk scores show drivers; agents only use facts they are given.
6. **Grounded** – rules compute numbers; AI explains. Outputs are validated and fall back to rules.
7. **Safe language** – abuse findings are "signals for human review"; a lint rewrites accusatory words.
8. **Prompt-injection aware** – data fields are passed as data; agents are told to ignore instructions inside them.
9. **Audit log + kill-switch** – every run is logged; one toggle turns AI off.
10. **Honest limits** – demo numbers prove nothing about real-world lift; production needs DPDP Act review, security review and a holdout test.
