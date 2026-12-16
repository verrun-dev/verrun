# gradle-project

A one-project Gradle build with the layout `verrun init` recognises: the wrapper, a settings script, a build
script that names a Java toolchain, and a JUnit test under `src/test`. Verrun's own tests read these files to
check what init proposes. No test runs Gradle: `gradlew` is a stand-in that says so, and
`gradle/wrapper/gradle-wrapper.jar` is an empty file with the name the real wrapper has.
