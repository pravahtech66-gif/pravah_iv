package com.pravah.agent.datamodels.ping;

import java.time.Instant;
import java.util.UUID;

public record PingRequestMessage(
        UUID requestId,
        Instant sentAt) {}
