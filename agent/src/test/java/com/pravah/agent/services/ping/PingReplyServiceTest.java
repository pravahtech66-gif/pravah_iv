package com.pravah.agent.services.ping;

import static org.assertj.core.api.Assertions.assertThat;

import com.pravah.agent.config.AgentProperties;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

class PingReplyServiceTest {

    private static final String BOX_ID = "6f1c2b1e-3a4d-4f7e-9b2a-1c0d5e6f7a8b";
    private static final String REQUEST_TOPIC = "pravah/boxes/" + BOX_ID + "/ping/request";
    private static final String REPLY_TOPIC = "pravah/boxes/" + BOX_ID + "/ping/reply";
    private static final Instant FIXED_INSTANT = Instant.parse("2026-12-04T10:15:30.410Z");

    private final JsonMapper jsonMapper = JsonMapper.builder().build();
    private FakeIotMqttClient mqttClient;

    @BeforeEach
    void createService() {
        mqttClient = new FakeIotMqttClient();
        new PingReplyService(
                mqttClient,
                jsonMapper,
                Clock.fixed(FIXED_INSTANT, ZoneOffset.UTC),
                new AgentProperties(BOX_ID, "endpoint", "cert", "key"));
    }

    @Test
    void subscribesToRequestTopicForItsBoxId() {
        assertThat(mqttClient.subscribedTopicFilters).containsExactly(REQUEST_TOPIC);
    }

    @Test
    void validRequestPublishesOneReplyWithBoxTime() {
        String requestId = "11111111-2222-3333-4444-555555555555";

        mqttClient.deliverMessage(
                REQUEST_TOPIC,
                "{\"requestId\":\"" + requestId + "\",\"sentAt\":\"2026-12-04T10:15:30.120Z\"}");

        assertThat(mqttClient.publishedMessages).hasSize(1);
        FakeIotMqttClient.PublishedMessage published = mqttClient.publishedMessages.get(0);
        assertThat(published.topic()).isEqualTo(REPLY_TOPIC);
        JsonNode reply = jsonMapper.readTree(published.payload());
        assertThat(reply.get("requestId").asString()).isEqualTo(requestId);
        assertThat(reply.get("status").asInt()).isEqualTo(200);
        assertThat(reply.get("boxTime").asString()).isEqualTo("2026-12-04T10:15:30.410Z");
    }

    @Test
    void requestIdIsEchoedExactlyAsSent() {
        mqttClient.deliverMessage(REQUEST_TOPIC, "{\"requestId\":\"ABC-Not-A-UUID\"}");

        JsonNode reply = jsonMapper.readTree(mqttClient.publishedMessages.get(0).payload());
        assertThat(reply.get("requestId").asString()).isEqualTo("ABC-Not-A-UUID");
    }

    @Test
    void aMalformedSentAtDoesNotStopTheReply() {
        mqttClient.deliverMessage(REQUEST_TOPIC, "{\"requestId\":\"r-1\",\"sentAt\":\"yesterday\"}");

        assertThat(mqttClient.publishedMessages).hasSize(1);
    }

    @Test
    void invalidJsonPublishesNothing() {
        mqttClient.deliverMessage(REQUEST_TOPIC, "not json");

        assertThat(mqttClient.publishedMessages).isEmpty();
    }

    @Test
    void missingRequestIdPublishesNothing() {
        mqttClient.deliverMessage(REQUEST_TOPIC, "{\"sentAt\":\"2026-12-04T10:15:30.120Z\"}");

        assertThat(mqttClient.publishedMessages).isEmpty();
    }
}
