package com.pravah.agent;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

@SpringBootApplication
@ConfigurationPropertiesScan
public class PravahAgentApplication {

    public static void main(String[] args) {
        SpringApplication.run(PravahAgentApplication.class, args);
    }
}
