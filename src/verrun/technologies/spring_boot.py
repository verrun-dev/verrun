"""A small Spring Boot service to start from. Maven recognises the written project, so nothing is recognised here."""
import re

from verrun.proposal_common import starter_documents

__all__ = ["recognise"]
ORDER = 15
STARTER_ORDER = 80

STARTER = "Spring Boot service with Maven and Java 21"
STARTER_SUBJECT = "Order"
TEST_COMMAND = "mvn test"

POM = '''<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0"
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>

  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>4.1.1</version>
    <relativePath/>
  </parent>

  <groupId>demo</groupId>
  <artifactId>@ARTIFACT@</artifactId>
  <version>1.0-SNAPSHOT</version>

  <properties>
    <java.version>21</java.version>
  </properties>

  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-webmvc</artifactId>
    </dependency>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-jdbc</artifactId>
    </dependency>
    <dependency>
      <groupId>org.postgresql</groupId>
      <artifactId>postgresql</artifactId>
      <scope>runtime</scope>
    </dependency>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-webmvc-test</artifactId>
      <scope>test</scope>
    </dependency>
    <dependency>
      <groupId>com.h2database</groupId>
      <artifactId>h2</artifactId>
      <scope>test</scope>
    </dependency>
  </dependencies>

  <build>
    <plugins>
      <plugin>
        <groupId>org.springframework.boot</groupId>
        <artifactId>spring-boot-maven-plugin</artifactId>
      </plugin>
    </plugins>
  </build>
</project>
'''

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

SETTINGS = '''spring:
  datasource:
    url: ${DATABASE_URL:jdbc:postgresql://localhost:5432/@DATABASE@}
    username: ${DATABASE_USER:}
    password: ${DATABASE_PASSWORD:}
  sql:
    init:
      mode: always
'''

SCHEMA = '''create table if not exists @TABLE@ (
    id uuid primary key,
    reference varchar(100) not null unique
);
'''

H2_SETTINGS = '''spring:
  datasource:
    url: jdbc:h2:mem:@DATABASE@;MODE=PostgreSQL;DB_CLOSE_DELAY=-1
    username: sa
    password: ""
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

DATABASE_NOTES = '''
## Database

The service uses PostgreSQL. Set `DATABASE_URL`, `DATABASE_USER` and `DATABASE_PASSWORD` in your shell before you
start it with `mvn spring-boot:run`. `src/main/resources/schema.sql` creates the table.

`mvn test` needs no database server: the integration tests use H2 in memory, in the test profile `h2`. H2 does not
prove PostgreSQL's locking, concurrency or own SQL. Test those against PostgreSQL.
'''


def plural(word):
    if re.search(r"[^aeiou]y$", word):
        return word[:-1] + "ies"
    return word + ("es" if re.search(r"(s|x|z|ch|sh)$", word) else "s")


def starter(project, about, subject):
    """One small service from HTTP to the table: the files it owns, and every file as text. Nothing is written here."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", subject).lower()
    path = plural(words)
    package = path.replace("-", "")
    artifact = re.sub(r"[^a-z0-9-]", "-", project.lower()).strip("-") or "project"
    values = {"SUBJECT": subject, "PACKAGE": package, "PATH": path, "TABLE": words.replace("-", "_") + "_record",
              "ARTIFACT": artifact, "DATABASE": artifact.replace("-", "_")}
    main, test = f"src/main/java/demo/{package}/{subject}", f"src/test/java/demo/{package}/{subject}"
    templates = {
        "pom.xml": POM, "src/main/java/demo/Application.java": APPLICATION, main + ".java": DOMAIN,
        main + "Repository.java": REPOSITORY, main + "Service.java": SERVICE,
        f"src/main/java/demo/{package}/ReferenceTakenException.java": TAKEN, main + "Controller.java": CONTROLLER,
        "src/main/resources/application.yml": SETTINGS, "src/main/resources/schema.sql": SCHEMA,
        test + "Test.java": UNIT_TEST, test + "ApiTest.java": API_TEST,
        "src/test/resources/application-h2.yml": H2_SETTINGS}
    files = {name: re.sub("@(" + "|".join(values) + ")@", lambda found: values[found[1]], text)
             for name, text in templates.items()}
    documents = starter_documents(project, about, "src/main/java/demo/", "src/test/java/demo/", TEST_COMMAND, "target/")
    documents["README.md"] += DATABASE_NOTES
    return tuple(files), {**files, **documents, ".gitignore": "target/\n"}


def recognise(root, names, read, project, tracked):
    return None
