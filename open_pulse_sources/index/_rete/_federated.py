"""Register the rete discoverer with the federated discover/hydrate registry.

Imported lazily by ``open_pulse_sources.index._federated.dh_registry.load_*``
(``"_rete"`` is in its candidate list).

Discoverer only — there is no rete *hydrator*. Hydrators own writes to a local
store, and this package deliberately has none: it discovers seeds that the
existing OpenAlex/Zenodo hydrators then fetch and persist through their own
canonical APIs.
"""

from __future__ import annotations

from open_pulse_sources.index._federated.dh_registry import register_discoverer
from open_pulse_sources.index._rete.discover import DISCOVERER

register_discoverer(DISCOVERER)
