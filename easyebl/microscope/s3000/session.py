"""Convenience wrapper that opens the port(s) and builds both clients."""

from __future__ import annotations

from dataclasses import dataclass, field

from .channel import FramedLineChannel, LineChannel
from .sem import SemClient, Timeouts
from .simulator import FramedStagePort, SimOptions, SimulatedInstrument
from .stage import CoordinateCodec, StageClient
from .transport import SerialTransport, Transport


@dataclass
class Session:
    """A SEM client and a stage client over one shared port or two separate ports.

    With ``stage_port=`` the stage controller is on its own line (4800 8N1, framed lines –
    :class:`~easyebl.microscope.s3000.channel.FramedLineChannel`, docs/s3000/stage_controller_link.md);
    without it both share the SEM's port and the SEM relays the stage lines (``#STAGE ON``).
    """

    sem: SemClient
    stage: StageClient
    channels: list[LineChannel] = field(default_factory=list)
    simulator: SimulatedInstrument | None = None
    #: the simulated stage controller when it has a port of its own (else the stage is in *simulator*)
    stage_simulator: SimulatedInstrument | None = None

    @property
    def sem_channel(self) -> LineChannel:
        return self.channels[0]

    @property
    def stage_channel(self) -> LineChannel:
        return self.channels[-1]

    @property
    def separate_stage(self) -> bool:
        return len(self.channels) > 1

    @classmethod
    def from_transports(
        cls,
        sem_transport: Transport | None,
        stage_transport: Transport | None = None,
        *,
        framed_stage: bool = True,
        sem_opener=None,
        stage_opener=None,
        low_vacuum_capable: bool = False,
        timeouts: Timeouts | None = None,
        codec: CoordinateCodec | None = None,
        **stage_kw,
    ) -> "Session":
        """The clients on their channels.  With an opener a channel can start closed (transport None)
        and be reopened later (``channel.reopen()``)."""
        sem_ch = LineChannel(sem_transport, opener=sem_opener)
        channels = [sem_ch]
        if stage_transport is None and stage_opener is None:
            stage_ch = sem_ch
        else:
            stage_ch = (FramedLineChannel if framed_stage else LineChannel)(stage_transport, opener=stage_opener)
            channels.append(stage_ch)
            if framed_stage:  # answers matched by letter: no listening for strays after a read
                stage_kw.setdefault("extra_ack_window", 0.0)
        sem = SemClient(sem_ch, timeouts=timeouts, low_vacuum_capable=low_vacuum_capable)
        stage = StageClient(stage_ch, codec=codec, **stage_kw)
        return cls(sem=sem, stage=stage, channels=channels)

    @classmethod
    def open(
        cls,
        port: str,
        *,
        stage_port: str | None = None,
        rtscts: bool = False,
        dsrdtr: bool = False,
        xonxoff: bool = False,
        baudrate: int = 9600,
        stage_baudrate: int = 4800,
        **kw,
    ) -> "Session":
        """Serial port(s), 8N1: the SEM at *baudrate* (the S-3000 uses 9600), the stage controller's own
        port (*stage_port*) at *stage_baudrate* (4800, framed lines).  A port that cannot be opened
        does not raise: its channel stays closed (``channel.error`` says why) and can be reopened."""
        flow = dict(rtscts=rtscts, dsrdtr=dsrdtr, xonxoff=xonxoff)
        sem_open = lambda: SerialTransport(port, baudrate=baudrate, **flow)  # noqa: E731
        stage_open = None
        if stage_port and stage_port != port:
            stage_open = lambda: SerialTransport(stage_port, baudrate=stage_baudrate)  # noqa: E731
        s = cls.from_transports(None, None, sem_opener=sem_open, stage_opener=stage_open, **kw)
        for ch in s.channels:
            try:
                ch.open()
            except Exception:  # noqa: BLE001 - kept in ch.error; the link starts not connected
                pass
        return s

    @classmethod
    def simulated(cls, options: SimOptions | None = None, *, separate_stage: bool = False, **kw) -> "Session":
        """A session backed by the in-process simulator: one shared port, or (*separate_stage*) the
        stage controller on a framed port of its own (:class:`FramedStagePort`)."""
        sim = SimulatedInstrument(options or SimOptions())
        kw.setdefault("low_vacuum_capable", sim.options.low_vacuum_capable)
        if not separate_stage:
            s = cls.from_transports(sim, **kw)
            s.simulator = sim
            return s
        port = FramedStagePort()
        s = cls.from_transports(sim, port, **kw)
        s.simulator, s.stage_simulator = sim, port.inner
        return s

    def close(self) -> None:
        for ch in self.channels:
            ch.close()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
