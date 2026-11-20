"""Advisory AI labelling (DESIGN §8, ADR-0001, ADR-0014): the rules decide, the AI only
explains.

* ``contract``: labels, confidence, output schema and strict validation.
* ``features`` / ``prompt``: candidates, feature records and prompt text.
* ``privacy``: endpoint classes, masking, the per-install secret key.
* ``backend`` / ``openai_compat`` / ``anthropic_backend`` / ``factory``: the backends.
* ``pricing``: the cloud price table and the cost guard.
* ``state``: ``state.db`` (result cache, consent records).
* ``keystore``: API keys in the Windows Credential Manager.
* ``engine`` / ``models``: the bundled llama-server and the local model.
* ``settings``: the AI settings file.
* ``runner``: one labelling run over a space view (results reach the screen through
  ``session.advisory``, display only).
"""
