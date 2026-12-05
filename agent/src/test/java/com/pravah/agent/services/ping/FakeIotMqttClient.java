package com.pravah.agent.services.ping;

import com.pravah.agent.iot.IotMqttClient;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.function.BiConsumer;

class FakeIotMqttClient implements IotMqttClient {

    record PublishedMessage(
            String topic,
            byte[] payload) {}

    final List<String> subscribedTopicFilters = new ArrayList<>();
    final List<PublishedMessage> publishedMessages = new ArrayList<>();
    private BiConsumer<String, byte[]> subscribedHandler;

    @Override
    public CompletableFuture<Void> publishMessage(String topic, byte[] payload) {
        publishedMessages.add(new PublishedMessage(topic, payload));
        return CompletableFuture.completedFuture(null);
    }

    @Override
    public void subscribeToTopic(String topicFilter, BiConsumer<String, byte[]> messageHandler) {
        subscribedTopicFilters.add(topicFilter);
        subscribedHandler = messageHandler;
    }

    void deliverMessage(String topic, String payload) {
        subscribedHandler.accept(topic, payload.getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }
}
