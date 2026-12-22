"""Reference agents: complete voice agents the benchmark provides around models that are not voice agents.

A realtime speech interface is evaluated as it is (:mod:`duplexcua.agents.realtime`). A text model with separate
speech services (:mod:`.cascade`) and an audio-input model (:mod:`.omni`) need turn taking, interruption handling,
context management and speech synthesis around them; the sessions here supply these. The scores of such a system
are those of the model together with the reference agent.
"""
