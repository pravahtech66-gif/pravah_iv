package com.pravah.agent.services.ping;

import com.pravah.agent.config.AgentProperties;
import com.pravah.agent.datamodels.ping.PingReplyMessage;
import com.pravah.agent.datamodels.ping.PingRequestMessage;
import com.pravah.agent.iot.IotMqttClient;
import java.time.Clock;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.json.JsonMapper;

@Service
public class PingReplyService {

    private static final Logger log = LoggerFactory.getLogger(PingReplyService.class);

    private final IotMqttClient mqttClient;
    private final JsonMapper jsonMapper;
    private final Clock clock;
    private final String replyTopic;

    public PingReplyService(
            IotMqttClient mqttClient,
            JsonMapper jsonMapper,
            Clock clock,
            AgentProperties properties) {
        this.mqttClient = mqttClient;
        this.jsonMapper = jsonMapper;
        this.clock = clock;
        String topicPrefix = "pravah/boxes/" + properties.boxId() + "/ping/";
        this.replyTopic = topicPrefix + "reply";
        mqttClient.subscribeToTopic(topicPrefix + "request", this::replyToPing);
    }

    private void replyToPing(String topic, byte[] payload) {
        PingRequestMessage request;
        try {
            request = jsonMapper.readValue(payload, PingRequestMessage.class);
        } catch (JacksonException failure) {
            log.warn("Ignoring ping request on {}: not readable as a ping request", topic);
            return;
        }
        if (request == null || request.requestId() == null || request.requestId().isBlank()) {
            log.warn("Ignoring ping request on {}: no requestId", topic);
            return;
        }
        PingReplyMessage reply = new PingReplyMessage(request.requestId(), 200, clock.instant());
        mqttClient
                .publishMessage(replyTopic, jsonMapper.writeValueAsBytes(reply))
                .whenComplete(
                        (accepted, failure) -> {
                            if (failure == null) {
                                log.info("Answered ping {}", reply.requestId());
                            } else {
                                log.warn(
                                        "Reply to ping {} was not accepted by AWS IoT Core",
                                        reply.requestId(),
                                        failure);
                            }
                        });
    }
}
