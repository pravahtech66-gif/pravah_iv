package com.pravah.agent.iot;

import com.pravah.agent.config.AgentProperties;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.BiConsumer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import software.amazon.awssdk.crt.mqtt5.Mqtt5Client;
import software.amazon.awssdk.crt.mqtt5.Mqtt5ClientOptions;
import software.amazon.awssdk.crt.mqtt5.OnAttemptingConnectReturn;
import software.amazon.awssdk.crt.mqtt5.OnConnectionFailureReturn;
import software.amazon.awssdk.crt.mqtt5.OnConnectionSuccessReturn;
import software.amazon.awssdk.crt.mqtt5.OnDisconnectionReturn;
import software.amazon.awssdk.crt.mqtt5.OnStoppedReturn;
import software.amazon.awssdk.crt.mqtt5.PublishResult;
import software.amazon.awssdk.crt.mqtt5.PublishReturn;
import software.amazon.awssdk.crt.mqtt5.QOS;
import software.amazon.awssdk.crt.mqtt5.packets.ConnectPacket;
import software.amazon.awssdk.crt.mqtt5.packets.PubAckPacket;
import software.amazon.awssdk.crt.mqtt5.packets.PublishPacket;
import software.amazon.awssdk.crt.mqtt5.packets.SubscribePacket;
import software.amazon.awssdk.iot.AwsIotMqtt5ClientBuilder;

public class AwsIotMqttClient implements IotMqttClient, AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(AwsIotMqttClient.class);

    private final Map<String, BiConsumer<String, byte[]>> handlersByTopicFilter =
            new ConcurrentHashMap<>();
    private final Mqtt5Client mqttClient;

    public AwsIotMqttClient(AgentProperties properties) {
        try (AwsIotMqtt5ClientBuilder builder =
                AwsIotMqtt5ClientBuilder.newDirectMqttBuilderWithMtlsFromPath(
                        properties.iotEndpoint(), properties.certificatePath(), properties.privateKeyPath())) {
            builder.withConnectProperties(
                    new ConnectPacket.ConnectPacketBuilder().withClientId(properties.boxId()));
            builder.withSessionBehavior(Mqtt5ClientOptions.ClientSessionBehavior.CLEAN);
            builder.withOfflineQueueBehavior(
                    Mqtt5ClientOptions.ClientOfflineQueueBehavior.FAIL_ALL_ON_DISCONNECT);
            builder.withLifeCycleEvents(new ConnectionEvents());
            builder.withPublishEvents(this::dispatchReceivedMessage);
            mqttClient = builder.build();
        }
        mqttClient.start();
        log.info("Connecting to AWS IoT Core at {} as {}", properties.iotEndpoint(), properties.boxId());
    }

    @Override
    public CompletableFuture<Void> publishMessage(String topic, byte[] payload) {
        if (!mqttClient.getIsConnected()) {
            return CompletableFuture.failedFuture(
                    new IllegalStateException("Not connected to AWS IoT Core"));
        }
        return mqttClient
                .publish(
                        new PublishPacket.PublishPacketBuilder()
                                .withTopic(topic)
                                .withQOS(QOS.AT_LEAST_ONCE)
                                .withPayload(payload)
                                .build())
                .thenAccept(AwsIotMqttClient::requirePublishAccepted);
    }

    @Override
    public void subscribeToTopic(String topicFilter, BiConsumer<String, byte[]> messageHandler) {
        handlersByTopicFilter.put(topicFilter, messageHandler);
        if (mqttClient.getIsConnected()) {
            sendSubscription(topicFilter);
        }
    }

    @Override
    public void close() {
        mqttClient.stop(null);
        mqttClient.close();
    }

    private void sendSubscription(String topicFilter) {
        mqttClient
                .subscribe(
                        new SubscribePacket.SubscribePacketBuilder()
                                .withSubscription(topicFilter, QOS.AT_LEAST_ONCE)
                                .build())
                .whenComplete(
                        (subAck, failure) -> {
                            if (failure != null) {
                                log.error("Subscribing to {} failed", topicFilter, failure);
                            }
                        });
    }

    private static void requirePublishAccepted(PublishResult publishResult) {
        PubAckPacket pubAck = publishResult.getResultPubAck();
        if (pubAck != null && pubAck.getReasonCode().getValue() >= 0x80) {
            throw new IllegalStateException(
                    "AWS IoT Core refused the message: " + pubAck.getReasonCode());
        }
    }

    private void dispatchReceivedMessage(Mqtt5Client client, PublishReturn publishReturn) {
        PublishPacket packet = publishReturn.getPublishPacket();
        handlersByTopicFilter.forEach(
                (topicFilter, handler) -> {
                    if (topicMatchesFilter(packet.getTopic(), topicFilter)) {
                        handler.accept(packet.getTopic(), packet.getPayload());
                    }
                });
    }

    static boolean topicMatchesFilter(String topic, String topicFilter) {
        String[] topicLevels = topic.split("/", -1);
        String[] filterLevels = topicFilter.split("/", -1);
        for (int level = 0; level < filterLevels.length; level++) {
            if (filterLevels[level].equals("#")) {
                return true;
            }
            if (level >= topicLevels.length) {
                return false;
            }
            if (!filterLevels[level].equals("+") && !filterLevels[level].equals(topicLevels[level])) {
                return false;
            }
        }
        return topicLevels.length == filterLevels.length;
    }

    private class ConnectionEvents implements Mqtt5ClientOptions.LifecycleEvents {

        @Override
        public void onAttemptingConnect(Mqtt5Client client, OnAttemptingConnectReturn result) {}

        @Override
        public void onConnectionSuccess(Mqtt5Client client, OnConnectionSuccessReturn result) {
            log.info("Connected to AWS IoT Core");
            handlersByTopicFilter.keySet().forEach(AwsIotMqttClient.this::sendSubscription);
        }

        @Override
        public void onConnectionFailure(Mqtt5Client client, OnConnectionFailureReturn result) {
            log.warn("Connecting to AWS IoT Core failed (CRT error {}); retrying", result.getErrorCode());
        }

        @Override
        public void onDisconnection(Mqtt5Client client, OnDisconnectionReturn result) {
            log.warn("Disconnected from AWS IoT Core (CRT error {}); reconnecting", result.getErrorCode());
        }

        @Override
        public void onStopped(Mqtt5Client client, OnStoppedReturn result) {}
    }
}
