package com.pravah.agent.iot;

import java.util.function.BiConsumer;

public interface IotMqttClient {

    void publishMessage(String topic, byte[] payload);

    void subscribeToTopic(String topicFilter, BiConsumer<String, byte[]> messageHandler);
}
