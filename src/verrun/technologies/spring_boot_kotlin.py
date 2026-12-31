"""The service of spring_boot.py in Kotlin. Maven recognises the written project, so nothing is recognised here."""
from verrun.technologies._spring_starter import QUESTIONS, SUBJECT, Language, generate

__all__ = ["recognise"]
ORDER = 16
STARTER_ORDER = 85

STARTER = "Spring Boot service with Maven and Kotlin"
STARTER_SUBJECT = SUBJECT
STARTER_QUESTIONS = QUESTIONS

DEPENDENCIES = '''
    <dependency>
      <groupId>org.jetbrains.kotlin</groupId>
      <artifactId>kotlin-reflect</artifactId>
    </dependency>
    <dependency>
      <groupId>tools.jackson.module</groupId>
      <artifactId>jackson-module-kotlin</artifactId>
    </dependency>'''

HTTP_DEPENDENCIES = '''
    <dependency>
      <groupId>io.github.httpkt</groupId>
      <artifactId>httpkt-dsl</artifactId>
      <version>1.2.0</version>
    </dependency>'''

TEST_DEPENDENCIES = '''
    <dependency>
      <groupId>org.jetbrains.kotlin</groupId>
      <artifactId>kotlin-test-junit5</artifactId>
      <scope>test</scope>
    </dependency>'''

SOURCE_FOLDERS = '''
    <sourceDirectory>src/main/kotlin</sourceDirectory>
    <testSourceDirectory>src/test/kotlin</testSourceDirectory>'''

# Kotlin classes are final. The spring plugin opens those Spring must subclass, such as one with @Transactional.
COMPILER = '''
      <plugin>
        <groupId>org.jetbrains.kotlin</groupId>
        <artifactId>kotlin-maven-plugin</artifactId>
        <configuration>
          <compilerPlugins>
            <plugin>spring</plugin>
          </compilerPlugins>
        </configuration>
        <dependencies>
          <dependency>
            <groupId>org.jetbrains.kotlin</groupId>
            <artifactId>kotlin-maven-allopen</artifactId>
            <version>${kotlin.version}</version>
          </dependency>
        </dependencies>
      </plugin>'''

APPLICATION = '''package demo

import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.runApplication

@SpringBootApplication
class Application

fun main(args: Array<String>) {
    runApplication<Application>(*args)
}
'''

DOMAIN = '''package demo.@PACKAGE@

import java.util.UUID

/** The reference is the caller's own name for it. It is never blank, and no two share one. */
data class @SUBJECT@(val id: UUID, val reference: String) {
    init {
        require(reference.length in 1..MAX_REFERENCE && reference == reference.trim()) {
            "reference must hold 1 to $MAX_REFERENCE characters"
        }
    }

    companion object {
        const val MAX_REFERENCE = 100

        fun create(reference: String) = @SUBJECT@(UUID.randomUUID(), reference.trim())
    }
}
'''

REPOSITORY = '''package demo.@PACKAGE@

import java.util.UUID
import kotlin.jvm.optionals.getOrNull
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository

@Repository
class @SUBJECT@Repository(private val jdbc: JdbcClient) {
    fun insert(created: @SUBJECT@) {
        jdbc.sql("insert into @TABLE@ (id, reference) values (:id, :reference)")
            .param("id", created.id)
            .param("reference", created.reference)
            .update()
    }

    fun find(id: UUID): @SUBJECT@? =
        jdbc.sql("select id, reference from @TABLE@ where id = :id")
            .param("id", id)
            .query { row, _ -> @SUBJECT@(row.getObject("id", UUID::class.java), row.getString("reference")) }
            .optional()
            .getOrNull()
}
'''

SERVICE = '''package demo.@PACKAGE@

import java.util.UUID
import org.springframework.dao.DuplicateKeyException
import org.springframework.stereotype.Service

@Service
class @SUBJECT@Service(private val repository: @SUBJECT@Repository) {
    /** The unique index decides, so two calls at the same time cannot both succeed. */
    fun create(reference: String): @SUBJECT@ {
        val created = @SUBJECT@.create(reference)
        try {
            repository.insert(created)
        } catch (taken: DuplicateKeyException) {
            throw ReferenceTakenException(created.reference)
        }
        return created
    }

    fun find(id: UUID): @SUBJECT@? = repository.find(id)
}
'''

TAKEN = '''package demo.@PACKAGE@

class ReferenceTakenException(reference: String) : RuntimeException("reference is already used: $reference")
'''

CONTROLLER = '''package demo.@PACKAGE@

import java.net.URI
import java.util.UUID
import org.springframework.http.HttpStatus
import org.springframework.http.ProblemDetail
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.ExceptionHandler
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController

@RestController
@RequestMapping("/@PATH@")
class @SUBJECT@Controller(private val service: @SUBJECT@Service) {
    data class CreateRequest(val reference: String)

    @PostMapping
    fun create(@RequestBody request: CreateRequest): ResponseEntity<@SUBJECT@> {
        val created = service.create(request.reference)
        return ResponseEntity.created(URI.create("/@PATH@/${created.id}")).body(created)
    }

    @GetMapping("/{id}")
    fun find(@PathVariable id: UUID): ResponseEntity<@SUBJECT@> = ResponseEntity.ofNullable(service.find(id))

    @ExceptionHandler
    fun invalid(error: IllegalArgumentException): ProblemDetail =
        ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, error.message)

    @ExceptionHandler
    fun taken(error: ReferenceTakenException): ProblemDetail =
        ProblemDetail.forStatusAndDetail(HttpStatus.CONFLICT, error.message)
}
'''

UNIT_TEST = '''package demo.@PACKAGE@

import java.util.UUID
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

class @SUBJECT@Test {
    @Test
    fun keepsTheReferenceWithoutSurroundingSpace() {
        assertEquals("A-1", @SUBJECT@.create(" A-1 ").reference)
    }

    @Test
    fun refusesABlankOrTooLongReference() {
        assertFailsWith<IllegalArgumentException> { @SUBJECT@.create("  ") }
        assertFailsWith<IllegalArgumentException> { @SUBJECT@.create("x".repeat(101)) }
    }

    @Test
    fun noWayToMakeOneSkipsTheRule() {
        assertFailsWith<IllegalArgumentException> { @SUBJECT@(UUID.randomUUID(), " A-1 ") }
        assertFailsWith<IllegalArgumentException> { @SUBJECT@.create("A-1").copy(reference = "") }
    }
}
'''

API_TEST = '''package demo.@PACKAGE@

import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.http.MediaType
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.test.context.ActiveProfiles
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.get
import org.springframework.test.web.servlet.post

// From HTTP to the table and back. H2 stands in for PostgreSQL only in the h2 test profile.
@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("h2")
class @SUBJECT@ApiTest @Autowired constructor(private val http: MockMvc, private val jdbc: JdbcClient) {
    @BeforeTest
    fun emptyTable() {
        jdbc.sql("delete from @TABLE@").update()
    }

    @Test
    fun createsStoresAndReturnsIt() {
        val location = create("A-1").andExpect {
            status { isCreated() }
            jsonPath("$.reference") { value("A-1") }
        }.andReturn().response.getHeader("Location")!!
        http.get(location).andExpect {
            status { isOk() }
            jsonPath("$.reference") { value("A-1") }
        }
        assertEquals(1, stored())
    }

    @Test
    fun aRepeatedReferenceIsAConflictAndStoresNothingMore() {
        create("A-1").andExpect { status { isCreated() } }
        create("A-1").andExpect { status { isConflict() } }
        assertEquals(1, stored())
    }

    @Test
    fun aBlankReferenceIsRefusedAndStoresNothing() {
        create(" ").andExpect { status { isBadRequest() } }
        assertEquals(0, stored())
    }

    @Test
    fun aMissingReferenceIsRefusedAndStoresNothing() {
        post("{}").andExpect { status { isBadRequest() } }
        assertEquals(0, stored())
    }

    @Test
    fun anUnknownIdIsNotFound() {
        http.get("/@PATH@/00000000-0000-0000-0000-000000000000").andExpect { status { isNotFound() } }
    }

    private fun create(reference: String) = post("{\\"reference\\": \\"$reference\\"}")

    private fun post(body: String) = http.post("/@PATH@") {
        contentType = MediaType.APPLICATION_JSON
        content = body
    }

    private fun stored(): Int = jdbc.sql("select count(*) from @TABLE@").query(Int::class.java).single()
}
'''

POSTGRES_TEST = '''package demo.@PACKAGE@

import java.util.concurrent.Callable
import java.util.concurrent.CyclicBarrier
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.testcontainers.service.connection.ServiceConnection
import org.springframework.jdbc.core.simple.JdbcClient
import org.testcontainers.junit.jupiter.Container
import org.testcontainers.junit.jupiter.Testcontainers
import org.testcontainers.postgresql.PostgreSQLContainer

// What H2 cannot show. The database is a container made for this class. DATABASE_URL is not used.
@SpringBootTest
@Testcontainers
class @SUBJECT@PostgresIT @Autowired constructor(private val service: @SUBJECT@Service, private val jdbc: JdbcClient) {
    @BeforeTest
    fun emptyTable() {
        jdbc.sql("delete from @TABLE@").update()
    }

    @Test
    fun theDatabaseIsPostgreSql() {
        assertTrue(jdbc.sql("select version()").query(String::class.java).single().startsWith("PostgreSQL 17"))
    }

    @Test
    fun storesItAndReadsItBack() {
        val created = service.create("A-1")
        assertEquals(created, service.find(created.id))
    }

    @Test
    fun onlyOneOfManyCallersAtTheSameTimeGetsTheReference() {
        val together = CyclicBarrier(CALLERS)
        val caller = Callable {
            together.await(30, TimeUnit.SECONDS)
            try {
                service.create("A-1")
                true
            } catch (taken: ReferenceTakenException) {
                false
            }
        }
        val created = Executors.newFixedThreadPool(CALLERS).use { callers ->
            callers.invokeAll(List(CALLERS) { caller }).count { it.get() }
        }
        assertEquals(1, created)
        assertEquals(1, jdbc.sql("select count(*) from @TABLE@").query(Int::class.java).single())
    }

    companion object {
        private const val CALLERS = 8

        @Container
        @ServiceConnection
        @JvmStatic
        val DATABASE = PostgreSQLContainer("@IMAGE@")
    }
}
'''

PRICE_CLIENT = '''package demo.pricing

import io.github.httpkt.dsl.HttpKt
import io.github.httpkt.dsl.bodyAsOrNull
import io.github.httpkt.dsl.defaultObjectMapper
import io.github.httpkt.dsl.header
import java.io.IOException
import java.math.BigDecimal
import java.net.http.HttpClient
import java.net.http.HttpResponse
import java.time.Duration
import java.util.concurrent.ExecutionException
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import org.springframework.beans.factory.annotation.Value
import org.springframework.http.InvalidMediaTypeException
import org.springframework.http.MediaType
import org.springframework.stereotype.Component

/** Reads a price from another service. Every failure there becomes one exception here. */
@Component
class PriceLookupClient(
    @Value("\\${prices.url}") url: String,
    @Value("\\${prices.timeout}") timeout: Duration,
) : AutoCloseable {
    data class Price(val price: BigDecimal)

    private val transport = HttpClient.newBuilder()
        .connectTimeout(timeout)
        .followRedirects(HttpClient.Redirect.NEVER)
        .build()
    private val http = HttpKt(
        baseUrl = url,
        httpClient = transport,
        requestTimeout = timeout,
        objectMapper = defaultObjectMapper(ignoreUnknownProperties = true),
    )

    fun find(reference: String): Price = try {
        val response = request(reference)
        if (response.statusCode() !in 200..299) throw PriceUnavailableException()
        val type = MediaType.parseMediaType(response.header("Content-Type") ?: throw PriceUnavailableException())
        if (type.type != "application" || (type.subtype != "json" && type.subtypeSuffix != "json")) {
            throw PriceUnavailableException()
        }
        response.bodyAsOrNull<Price>()?.takeIf { it.price.signum() >= 0 } ?: throw PriceUnavailableException()
    } catch (failed: IOException) {
        throw PriceUnavailableException(failed)
    } catch (failed: InvalidMediaTypeException) {
        throw PriceUnavailableException(failed)
    } catch (failed: InterruptedException) {
        Thread.currentThread().interrupt()
        throw PriceUnavailableException(failed)
    }

    // On JDK 21 the transport timeout ends at the headers. Bound the body read too.
    private fun request(reference: String): HttpResponse<String> {
        val call = FutureTask { http.get("/prices/{reference}", reference) }
        Thread.startVirtualThread(call)
        return try {
            call.get(http.requestTimeout.toNanos(), TimeUnit.NANOSECONDS)
        } catch (failed: TimeoutException) {
            throw PriceUnavailableException(failed)
        } catch (failed: ExecutionException) {
            throw failed.cause ?: failed
        } finally {
            call.cancel(true)
        }
    }

    override fun close() = transport.close()
}
'''

PRICE_UNAVAILABLE = '''package demo.pricing

class PriceUnavailableException(cause: Throwable? = null) :
    RuntimeException("the price service gave no usable price", cause)
'''

PRICE_CONTROLLER = '''package demo.pricing

import demo.@PACKAGE@.@SUBJECT@Service
import java.util.UUID
import org.springframework.http.HttpStatus
import org.springframework.http.ProblemDetail
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.ExceptionHandler
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RestController

@RestController
class PriceLookupController(private val service: @SUBJECT@Service, private val prices: PriceLookupClient) {
    @GetMapping("/@PATH@/{id}/price")
    fun price(@PathVariable id: UUID): ResponseEntity<PriceLookupClient.Price> =
        ResponseEntity.ofNullable(service.find(id)?.let { prices.find(it.reference) })

    @ExceptionHandler
    fun unavailable(error: PriceUnavailableException): ProblemDetail =
        ProblemDetail.forStatusAndDetail(HttpStatus.BAD_GATEWAY, error.message)
}
'''

PRICE_CLIENT_TEST = '''package demo.pricing

import com.github.tomakehurst.wiremock.WireMockServer
import com.github.tomakehurst.wiremock.client.ResponseDefinitionBuilder
import com.github.tomakehurst.wiremock.client.WireMock.aResponse
import com.github.tomakehurst.wiremock.client.WireMock.get
import com.github.tomakehurst.wiremock.client.WireMock.okJson
import com.github.tomakehurst.wiremock.client.WireMock.serverError
import com.github.tomakehurst.wiremock.core.WireMockConfiguration.options
import java.math.BigDecimal
import java.time.Duration
import kotlin.test.AfterTest
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

// The other service is a local WireMock server on a free port. No real service is called.
class PriceLookupClientTest {
    private val server = WireMockServer(options().bindAddress("127.0.0.1").dynamicPort())

    @BeforeTest
    fun start() {
        server.start()
    }

    @AfterTest
    fun stop() {
        server.stop()
    }

    @Test
    fun readsThePrice() {
        answer(okJson("{\\"price\\": 12.50}"))
        assertEquals(BigDecimal("12.50"), lookup().price)
    }

    @Test
    fun encodesTheReferenceAsOneSegmentAndIgnoresExtraFields() {
        server.stubFor(get("/prices/A%2FB%20%3F").willReturn(okJson("""{"price": 3, "other": 2}""")))
        assertEquals(BigDecimal("3"), lookup("A/B ?").price)
    }

    @Test
    fun refusesJsonServedAsPlainText() {
        answer(aResponse().withHeader("Content-Type", "text/plain").withBody("""{"price": 10}"""))
        assertFailsWith<PriceUnavailableException> { lookup() }
    }

    @Test
    fun refusesAnAnswerWithoutAUsablePrice() {
        for (body in listOf("{}", "{\\"price\\": -1}", "not json")) {
            answer(okJson(body))
            assertFailsWith<PriceUnavailableException>(body) { lookup() }
        }
    }

    @Test
    fun reportsAnErrorFromTheOtherService() {
        answer(serverError())
        assertFailsWith<PriceUnavailableException> { lookup() }
    }

    @Test
    fun stopsWaitingAfterTheTimeout() {
        answer(aResponse().withFixedDelay(5_000))
        assertFailsWith<PriceUnavailableException> { lookup(timeout = Duration.ofMillis(200)) }
    }

    @Test
    fun boundsTheResponseBodyToo() {
        answer(okJson("""{"price": 10}""").withChunkedDribbleDelay(10, 2_000))
        assertFailsWith<PriceUnavailableException> { lookup(timeout = Duration.ofSeconds(1)) }
    }

    private fun answer(response: ResponseDefinitionBuilder) {
        server.stubFor(get("/prices/A-1").willReturn(response))
    }

    private fun lookup(reference: String = "A-1", timeout: Duration = Duration.ofSeconds(10)) =
        PriceLookupClient(server.baseUrl(), timeout).use { it.find(reference) }
}
'''

PRICE_API_TEST = '''package demo.pricing

import com.github.tomakehurst.wiremock.WireMockServer
import com.github.tomakehurst.wiremock.client.WireMock
import com.github.tomakehurst.wiremock.client.WireMock.okJson
import com.github.tomakehurst.wiremock.client.WireMock.serverError
import com.github.tomakehurst.wiremock.client.WireMock.urlPathMatching
import com.github.tomakehurst.wiremock.core.WireMockConfiguration.options
import demo.@PACKAGE@.@SUBJECT@Service
import java.util.UUID
import kotlin.test.BeforeTest
import kotlin.test.Test
import org.junit.jupiter.api.AfterAll
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.test.context.ActiveProfiles
import org.springframework.test.context.DynamicPropertyRegistry
import org.springframework.test.context.DynamicPropertySource
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.get

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("h2")
class PriceLookupApiTest @Autowired constructor(private val http: MockMvc, private val service: @SUBJECT@Service) {
    @BeforeTest
    fun forgetAnswers() {
        SERVER.resetAll()
    }

    @Test
    fun returnsThePriceOfTheOtherService() {
        SERVER.stubFor(WireMock.get(urlPathMatching("/prices/.*")).willReturn(okJson("{\\"price\\": 12.50}")))
        http.get("/@PATH@/${stored()}/price").andExpect {
            status { isOk() }
            jsonPath("$.price") { value(12.5) }
        }
    }

    @Test
    fun aFailureThereIsABadGatewayHere() {
        SERVER.stubFor(WireMock.get(urlPathMatching("/prices/.*")).willReturn(serverError()))
        http.get("/@PATH@/${stored()}/price").andExpect { status { isBadGateway() } }
    }

    private fun stored() = service.create("P-${UUID.randomUUID()}").id

    companion object {
        private val SERVER = WireMockServer(options().bindAddress("127.0.0.1").dynamicPort())

        @DynamicPropertySource
        @JvmStatic
        fun otherService(registry: DynamicPropertyRegistry) {
            SERVER.start()
            registry.add("prices.url", SERVER::baseUrl)
            registry.add("prices.timeout") { "10s" }
        }

        @AfterAll
        @JvmStatic
        fun stop() {
            SERVER.stop()
        }
    }
}
'''

KOTLIN = Language(
    folder="kotlin", suffix=".kt",
    main={"Application": APPLICATION, "@PACKAGE@/@SUBJECT@": DOMAIN, "@PACKAGE@/@SUBJECT@Repository": REPOSITORY,
          "@PACKAGE@/@SUBJECT@Service": SERVICE, "@PACKAGE@/ReferenceTakenException": TAKEN,
          "@PACKAGE@/@SUBJECT@Controller": CONTROLLER},
    tests={"@PACKAGE@/@SUBJECT@Test": UNIT_TEST, "@PACKAGE@/@SUBJECT@ApiTest": API_TEST},
    http_main={"pricing/PriceLookupClient": PRICE_CLIENT, "pricing/PriceUnavailableException": PRICE_UNAVAILABLE,
               "pricing/PriceLookupController": PRICE_CONTROLLER},
    http_tests={"pricing/PriceLookupClientTest": PRICE_CLIENT_TEST, "pricing/PriceLookupApiTest": PRICE_API_TEST},
    postgres_tests={"@PACKAGE@/@SUBJECT@PostgresIT": POSTGRES_TEST},
    dependencies=DEPENDENCIES, test_dependencies=TEST_DEPENDENCIES, http_dependencies=HTTP_DEPENDENCIES,
    source_folders=SOURCE_FOLDERS, compiler=COMPILER)


def starter(project, about, subject, options):
    return generate(KOTLIN, project, about, subject, options)


def recognise(root, names, read, project, tracked):
    return None
