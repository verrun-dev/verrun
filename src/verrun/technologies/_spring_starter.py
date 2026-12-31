"""What the Spring Boot starters share: the build file, settings, table and notes. Only the source language differs."""
import re
from typing import NamedTuple

from verrun.proposal_common import starter_documents

SUBJECT = "Order"
QUESTIONS = (("http", "Does it look up something in another service over HTTP? Adds an example price lookup"),
             ("postgres", "Should its tests also use a real PostgreSQL? Adds a test that needs Docker in every full check"))
TEST_COMMAND = "mvn test"
FULL_COMMAND = "mvn verify"
POSTGRES_IMAGE = "postgres:17-alpine"


class Language(NamedTuple):
    """The sources of one language, by name under demo/ without the suffix, and what its build file adds."""
    folder: str  # under src/main and src/test
    suffix: str
    main: dict
    tests: dict
    http_main: dict
    http_tests: dict
    postgres_tests: dict
    dependencies: str = ""
    test_dependencies: str = ""
    source_folders: str = ""
    compiler: str = ""
    http_dependencies: str = ""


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
    </dependency>@LANGUAGE@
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
    </dependency>@LANGUAGE_TESTS@@WIREMOCK@@CONTAINERS@
  </dependencies>

  <build>@SOURCES@
    <plugins>
      <plugin>
        <groupId>org.springframework.boot</groupId>
        <artifactId>spring-boot-maven-plugin</artifactId>
      </plugin>@COMPILER@@FAILSAFE@
    </plugins>
  </build>
</project>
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

WIREMOCK = '''
    <dependency>
      <groupId>org.wiremock</groupId>
      <artifactId>wiremock-standalone</artifactId>
      <version>3.13.2</version>
      <scope>test</scope>
    </dependency>'''

CONTAINERS = '''
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-testcontainers</artifactId>
      <scope>test</scope>
    </dependency>
    <dependency>
      <groupId>org.testcontainers</groupId>
      <artifactId>testcontainers-junit-jupiter</artifactId>
      <scope>test</scope>
    </dependency>
    <dependency>
      <groupId>org.testcontainers</groupId>
      <artifactId>testcontainers-postgresql</artifactId>
      <scope>test</scope>
    </dependency>'''

# Failsafe runs *IT classes in mvn verify and writes reports of its own. Verrun requires those for Testcontainers.
FAILSAFE = '''
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-failsafe-plugin</artifactId>
        <executions>
          <execution>
            <goals>
              <goal>integration-test</goal>
              <goal>verify</goal>
            </goals>
          </execution>
        </executions>
      </plugin>'''

PRICE_SETTINGS = '''prices:
  url: ${PRICES_URL:http://localhost:8081}
  timeout: 2s
'''

PRICE_NOTES = '''
## Prices from another service

`GET /@PATH@/ID/price` asks the service at `PRICES_URL`. The tests replace it with a WireMock server on a free local
port and call no real service.
'''

DATABASE_NOTES = '''
## Database

The service uses PostgreSQL. Set `DATABASE_URL`, `DATABASE_USER` and `DATABASE_PASSWORD` in your shell before you
start it with `mvn spring-boot:run`. `src/main/resources/schema.sql` creates the table.

`mvn test` needs no database server: the integration tests use H2 in memory, in the test profile `h2`. H2 does not
prove PostgreSQL's locking, concurrency or own SQL. Test those against PostgreSQL.
'''

POSTGRES_NOTES = '''
### Tests against PostgreSQL

`mvn verify` runs the same tests and then every `*IT` class. `@SUBJECT@PostgresIT` starts `@IMAGE@` in Docker with
Testcontainers and removes it afterwards. Docker must be running, and the first run downloads the image. Without Docker
these tests fail. They are never skipped, because a skipped test proves nothing.
'''


def plural(word):
    if re.search(r"[^aeiou]y$", word):
        return word[:-1] + "ies"
    return word + ("es" if re.search(r"(s|x|z|ch|sh)$", word) else "s")


def generate(language, project, about, subject, options):
    """One small service from HTTP to the table: the files it owns, and every file as text. Nothing is written here."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", subject).lower()
    path = plural(words)
    package = path.replace("-", "")
    # A legal subject can become a Java or Kotlin keyword after pluralization (Thi -> this).
    if package in {"as", "class", "extends", "implements", "is", "this", "throws"}:
        package += "domain"
    artifact = re.sub(r"[^a-z0-9-]", "-", project.lower()).strip("-") or "project"
    http, postgres = "http" in options, "postgres" in options
    values = {"SUBJECT": subject, "PACKAGE": package, "PATH": path,
              "TABLE": words.replace("-", "_") + "_record", "ARTIFACT": artifact, "DATABASE": artifact.replace("-", "_"),
              "LANGUAGE": language.dependencies + (language.http_dependencies if http else ""),
              "LANGUAGE_TESTS": language.test_dependencies,
              "SOURCES": language.source_folders, "COMPILER": language.compiler, "WIREMOCK": WIREMOCK if http else "",
              "CONTAINERS": CONTAINERS if postgres else "", "FAILSAFE": FAILSAFE if postgres else "",
              "IMAGE": POSTGRES_IMAGE}
    main, tests = f"src/main/{language.folder}/demo/", f"src/test/{language.folder}/demo/"

    def sources(folder, templates):
        return {folder + name + language.suffix: text for name, text in templates.items()}

    templates = {"pom.xml": POM, **sources(main, language.main),
                 "src/main/resources/application.yml": SETTINGS + (PRICE_SETTINGS if http else ""),
                 "src/main/resources/schema.sql": SCHEMA, **sources(tests, language.tests),
                 "src/test/resources/application-h2.yml": H2_SETTINGS}
    if http:
        templates |= sources(main, language.http_main) | sources(tests, language.http_tests)
    if postgres:
        templates |= sources(tests, language.postgres_tests)

    def filled(text):
        return re.sub("@(" + "|".join(values) + ")@", lambda found: values[found[1]], text)

    files = {filled(name): filled(text) for name, text in templates.items()}
    documents = starter_documents(project, about, main, tests, FULL_COMMAND if postgres else TEST_COMMAND, "target/")
    documents["README.md"] += (DATABASE_NOTES + (filled(POSTGRES_NOTES) if postgres else "")
                               + (filled(PRICE_NOTES) if http else ""))
    return tuple(files), {**files, **documents, ".gitignore": "target/\n"}
