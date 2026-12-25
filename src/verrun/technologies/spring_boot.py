"""A small Spring Boot service to start from. Maven recognises the written project, so nothing is recognised here."""
from verrun.technologies._spring_starter import QUESTIONS, SUBJECT, Language, generate

__all__ = ["recognise"]
ORDER = 15
STARTER_ORDER = 80

STARTER = "Spring Boot service with Maven and Java 21"
STARTER_SUBJECT = SUBJECT
STARTER_QUESTIONS = QUESTIONS

APPLICATION = '''package demo;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

@SpringBootApplication
public class Application {
    public static void main(String[] args) {
        SpringApplication.run(Application.class, args);
    }
}
'''

DOMAIN = '''package demo.@PACKAGE@;

import java.util.UUID;

/** The reference is the caller's own name for it. It is never blank, and no two share one. */
public record @SUBJECT@(UUID id, String reference) {
    public static final int MAX_REFERENCE = 100;

    public @SUBJECT@ {
        if (reference == null || reference.isBlank() || reference.length() > MAX_REFERENCE) {
            throw new IllegalArgumentException("reference must hold 1 to " + MAX_REFERENCE + " characters");
        }
        reference = reference.strip();
    }

    public static @SUBJECT@ create(String reference) {
        return new @SUBJECT@(UUID.randomUUID(), reference);
    }
}
'''

REPOSITORY = '''package demo.@PACKAGE@;

import java.util.Optional;
import java.util.UUID;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

@Repository
class @SUBJECT@Repository {
    private final JdbcClient jdbc;

    @SUBJECT@Repository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    void insert(@SUBJECT@ created) {
        jdbc.sql("insert into @TABLE@ (id, reference) values (:id, :reference)")
                .param("id", created.id())
                .param("reference", created.reference())
                .update();
    }

    Optional<@SUBJECT@> find(UUID id) {
        return jdbc.sql("select id, reference from @TABLE@ where id = :id")
                .param("id", id)
                .query((row, number) -> new @SUBJECT@(row.getObject("id", UUID.class), row.getString("reference")))
                .optional();
    }
}
'''

SERVICE = '''package demo.@PACKAGE@;

import java.util.Optional;
import java.util.UUID;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

@Service
public class @SUBJECT@Service {
    private final @SUBJECT@Repository repository;

    @SUBJECT@Service(@SUBJECT@Repository repository) {
        this.repository = repository;
    }

    /** The unique index decides, so two calls at the same time cannot both succeed. */
    public @SUBJECT@ create(String reference) {
        @SUBJECT@ created = @SUBJECT@.create(reference);
        try {
            repository.insert(created);
        } catch (DuplicateKeyException taken) {
            throw new ReferenceTakenException(created.reference());
        }
        return created;
    }

    public Optional<@SUBJECT@> find(UUID id) {
        return repository.find(id);
    }
}
'''

TAKEN = '''package demo.@PACKAGE@;

public class ReferenceTakenException extends RuntimeException {
    ReferenceTakenException(String reference) {
        super("reference is already used: " + reference);
    }
}
'''

CONTROLLER = '''package demo.@PACKAGE@;

import java.net.URI;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/@PATH@")
class @SUBJECT@Controller {
    record CreateRequest(String reference) {
    }

    private final @SUBJECT@Service service;

    @SUBJECT@Controller(@SUBJECT@Service service) {
        this.service = service;
    }

    @PostMapping
    ResponseEntity<@SUBJECT@> create(@RequestBody CreateRequest request) {
        @SUBJECT@ created = service.create(request.reference());
        return ResponseEntity.created(URI.create("/@PATH@/" + created.id())).body(created);
    }

    @GetMapping("/{id}")
    ResponseEntity<@SUBJECT@> find(@PathVariable("id") UUID id) {
        return ResponseEntity.of(service.find(id));
    }

    @ExceptionHandler
    ProblemDetail invalid(IllegalArgumentException error) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, error.getMessage());
    }

    @ExceptionHandler
    ProblemDetail taken(ReferenceTakenException error) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.CONFLICT, error.getMessage());
    }
}
'''

UNIT_TEST = '''package demo.@PACKAGE@;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import org.junit.jupiter.api.Test;

class @SUBJECT@Test {
    @Test
    void keepsTheReferenceWithoutSurroundingSpace() {
        assertEquals("A-1", @SUBJECT@.create(" A-1 ").reference());
    }

    @Test
    void refusesAMissingBlankOrTooLongReference() {
        assertThrows(IllegalArgumentException.class, () -> @SUBJECT@.create(null));
        assertThrows(IllegalArgumentException.class, () -> @SUBJECT@.create("  "));
        assertThrows(IllegalArgumentException.class, () -> @SUBJECT@.create("x".repeat(101)));
    }
}
'''

API_TEST = '''package demo.@PACKAGE@;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

/** From HTTP to the table and back. H2 stands in for PostgreSQL only in the h2 test profile. */
@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("h2")
class @SUBJECT@ApiTest {
    @Autowired
    private MockMvc http;

    @Autowired
    private JdbcClient jdbc;

    @BeforeEach
    void emptyTable() {
        jdbc.sql("delete from @TABLE@").update();
    }

    @Test
    void createsStoresAndReturnsIt() throws Exception {
        String location = create("A-1").andExpect(status().isCreated()).andExpect(jsonPath("$.reference").value("A-1"))
                .andReturn().getResponse().getHeader("Location");
        http.perform(get(location)).andExpect(status().isOk()).andExpect(jsonPath("$.reference").value("A-1"));
        assertEquals(1, stored());
    }

    @Test
    void aRepeatedReferenceIsAConflictAndStoresNothingMore() throws Exception {
        create("A-1").andExpect(status().isCreated());
        create("A-1").andExpect(status().isConflict());
        assertEquals(1, stored());
    }

    @Test
    void aBlankReferenceIsRefusedAndStoresNothing() throws Exception {
        create(" ").andExpect(status().isBadRequest());
        assertEquals(0, stored());
    }

    @Test
    void anUnknownIdIsNotFound() throws Exception {
        http.perform(get("/@PATH@/00000000-0000-0000-0000-000000000000")).andExpect(status().isNotFound());
    }

    private ResultActions create(String reference) throws Exception {
        return http.perform(post("/@PATH@").contentType(MediaType.APPLICATION_JSON)
                .content("{\\"reference\\": \\"" + reference + "\\"}"));
    }

    private int stored() {
        return jdbc.sql("select count(*) from @TABLE@").query(Integer.class).single();
    }
}
'''

POSTGRES_TEST = '''package demo.@PACKAGE@;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.Collections;
import java.util.concurrent.Callable;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;

/** What H2 cannot show. The database is a container made for this class. DATABASE_URL is not used. */
@SpringBootTest
@Testcontainers
class @SUBJECT@PostgresIT {
    private static final int CALLERS = 8;

    @Container
    @ServiceConnection
    static final PostgreSQLContainer DATABASE = new PostgreSQLContainer("@IMAGE@");

    @Autowired
    private @SUBJECT@Service service;

    @Autowired
    private JdbcClient jdbc;

    @BeforeEach
    void emptyTable() {
        jdbc.sql("delete from @TABLE@").update();
    }

    @Test
    void theDatabaseIsPostgreSql() {
        assertTrue(jdbc.sql("select version()").query(String.class).single().startsWith("PostgreSQL 17"));
    }

    @Test
    void storesItAndReadsItBack() {
        var created = service.create("A-1");
        assertEquals(created, service.find(created.id()).orElseThrow());
    }

    @Test
    void onlyOneOfManyCallersAtTheSameTimeGetsTheReference() throws Exception {
        var together = new CyclicBarrier(CALLERS);
        Callable<Boolean> caller = () -> {
            together.await(30, TimeUnit.SECONDS);
            try {
                service.create("A-1");
                return true;
            } catch (ReferenceTakenException taken) {
                return false;
            }
        };
        int created = 0;
        try (var callers = Executors.newFixedThreadPool(CALLERS)) {
            for (var answer : callers.invokeAll(Collections.nCopies(CALLERS, caller))) {
                created += answer.get() ? 1 : 0;
            }
        }
        assertEquals(1, created);
        assertEquals(1, jdbc.sql("select count(*) from @TABLE@").query(Integer.class).single());
    }
}
'''

PRICE_CLIENT = '''package demo.pricing;

import java.math.BigDecimal;
import java.net.http.HttpClient;
import java.time.Duration;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

/** Reads a price from another service. Every failure there becomes one exception here. */
@Component
class PriceLookupClient {
    record Price(BigDecimal price) {
    }

    private final RestClient http;

    PriceLookupClient(@Value("${prices.url}") String url, @Value("${prices.timeout}") Duration timeout) {
        var requests = new JdkClientHttpRequestFactory(HttpClient.newBuilder().connectTimeout(timeout).build());
        requests.setReadTimeout(timeout);
        http = RestClient.builder().baseUrl(url).requestFactory(requests).build();
    }

    Price find(String reference) {
        Price found;
        try {
            found = http.get().uri("/prices/{reference}", reference).retrieve().body(Price.class);
        } catch (RestClientException failed) {
            throw new PriceUnavailableException(failed);
        }
        if (found == null || found.price() == null || found.price().signum() < 0) {
            throw new PriceUnavailableException(null);
        }
        return found;
    }
}
'''

PRICE_UNAVAILABLE = '''package demo.pricing;

public class PriceUnavailableException extends RuntimeException {
    PriceUnavailableException(Throwable cause) {
        super("the price service gave no usable price", cause);
    }
}
'''

PRICE_CONTROLLER = '''package demo.pricing;

import demo.@PACKAGE@.@SUBJECT@Service;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RestController;

@RestController
class PriceLookupController {
    private final @SUBJECT@Service service;
    private final PriceLookupClient prices;

    PriceLookupController(@SUBJECT@Service service, PriceLookupClient prices) {
        this.service = service;
        this.prices = prices;
    }

    @GetMapping("/@PATH@/{id}/price")
    ResponseEntity<PriceLookupClient.Price> price(@PathVariable("id") UUID id) {
        return ResponseEntity.of(service.find(id).map(found -> prices.find(found.reference())));
    }

    @ExceptionHandler
    ProblemDetail unavailable(PriceUnavailableException error) {
        return ProblemDetail.forStatusAndDetail(HttpStatus.BAD_GATEWAY, error.getMessage());
    }
}
'''

PRICE_CLIENT_TEST = '''package demo.pricing;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.get;
import static com.github.tomakehurst.wiremock.client.WireMock.okJson;
import static com.github.tomakehurst.wiremock.client.WireMock.serverError;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import com.github.tomakehurst.wiremock.WireMockServer;
import com.github.tomakehurst.wiremock.client.ResponseDefinitionBuilder;
import java.math.BigDecimal;
import java.time.Duration;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/** The other service is a local WireMock server on a free port. No real service is called. */
class PriceLookupClientTest {
    private final WireMockServer server = new WireMockServer(options().bindAddress("127.0.0.1").dynamicPort());

    @BeforeEach
    void start() {
        server.start();
    }

    @AfterEach
    void stop() {
        server.stop();
    }

    @Test
    void readsThePrice() {
        answer(okJson("{\\"price\\": 12.50}"));
        assertEquals(new BigDecimal("12.50"), client(Duration.ofSeconds(10)).find("A-1").price());
    }

    @Test
    void refusesAnAnswerWithoutAUsablePrice() {
        for (String body : new String[] {"{}", "{\\"price\\": -1}", "not json"}) {
            answer(okJson(body));
            assertThrows(PriceUnavailableException.class, () -> client(Duration.ofSeconds(10)).find("A-1"), body);
        }
    }

    @Test
    void reportsAnErrorFromTheOtherService() {
        answer(serverError());
        assertThrows(PriceUnavailableException.class, () -> client(Duration.ofSeconds(10)).find("A-1"));
    }

    @Test
    void stopsWaitingAfterTheTimeout() {
        answer(aResponse().withFixedDelay(5_000));
        assertThrows(PriceUnavailableException.class, () -> client(Duration.ofMillis(200)).find("A-1"));
    }

    private void answer(ResponseDefinitionBuilder response) {
        server.stubFor(get("/prices/A-1").willReturn(response));
    }

    private PriceLookupClient client(Duration timeout) {
        return new PriceLookupClient(server.baseUrl(), timeout);
    }
}
'''

PRICE_API_TEST = '''package demo.pricing;

import static com.github.tomakehurst.wiremock.client.WireMock.okJson;
import static com.github.tomakehurst.wiremock.client.WireMock.serverError;
import static com.github.tomakehurst.wiremock.client.WireMock.urlPathMatching;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.options;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.github.tomakehurst.wiremock.WireMockServer;
import com.github.tomakehurst.wiremock.client.WireMock;
import demo.@PACKAGE@.@SUBJECT@Service;
import java.util.UUID;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("h2")
class PriceLookupApiTest {
    private static final WireMockServer SERVER = new WireMockServer(options().bindAddress("127.0.0.1").dynamicPort());

    @Autowired
    private MockMvc http;

    @Autowired
    private @SUBJECT@Service service;

    @DynamicPropertySource
    static void otherService(DynamicPropertyRegistry registry) {
        SERVER.start();
        registry.add("prices.url", SERVER::baseUrl);
        registry.add("prices.timeout", () -> "10s");
    }

    @AfterAll
    static void stop() {
        SERVER.stop();
    }

    @BeforeEach
    void forgetAnswers() {
        SERVER.resetAll();
    }

    @Test
    void returnsThePriceOfTheOtherService() throws Exception {
        SERVER.stubFor(WireMock.get(urlPathMatching("/prices/.*")).willReturn(okJson("{\\"price\\": 12.50}")));
        http.perform(get("/@PATH@/" + stored() + "/price")).andExpect(status().isOk())
                .andExpect(jsonPath("$.price").value(12.5));
    }

    @Test
    void aFailureThereIsABadGatewayHere() throws Exception {
        SERVER.stubFor(WireMock.get(urlPathMatching("/prices/.*")).willReturn(serverError()));
        http.perform(get("/@PATH@/" + stored() + "/price")).andExpect(status().isBadGateway());
    }

    private UUID stored() {
        return service.create("P-" + UUID.randomUUID()).id();
    }
}
'''

JAVA = Language(
    folder="java", suffix=".java",
    main={"Application": APPLICATION, "@PACKAGE@/@SUBJECT@": DOMAIN, "@PACKAGE@/@SUBJECT@Repository": REPOSITORY,
          "@PACKAGE@/@SUBJECT@Service": SERVICE, "@PACKAGE@/ReferenceTakenException": TAKEN,
          "@PACKAGE@/@SUBJECT@Controller": CONTROLLER},
    tests={"@PACKAGE@/@SUBJECT@Test": UNIT_TEST, "@PACKAGE@/@SUBJECT@ApiTest": API_TEST},
    http_main={"pricing/PriceLookupClient": PRICE_CLIENT, "pricing/PriceUnavailableException": PRICE_UNAVAILABLE,
               "pricing/PriceLookupController": PRICE_CONTROLLER},
    http_tests={"pricing/PriceLookupClientTest": PRICE_CLIENT_TEST, "pricing/PriceLookupApiTest": PRICE_API_TEST},
    postgres_tests={"@PACKAGE@/@SUBJECT@PostgresIT": POSTGRES_TEST})


def starter(project, about, subject, options):
    return generate(JAVA, project, about, subject, options)


def recognise(root, names, read, project, tracked):
    return None
