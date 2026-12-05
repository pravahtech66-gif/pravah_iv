package com.pravah.agent.iot;

import java.util.concurrent.CompletableFuture;
import java.util.function.BiConsumer;

public interface IotMqttClient {

    CompletableFuture<Void> publishMessage(String topic, byte[] payload);

    void subscribeToTopic(String topicFilter, BiConsumer<String, byte[]> messageHandler);
}
