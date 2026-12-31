//! Runs `cat-tool slice` against real `dotnet`, so it needs the .NET SDK and
//! the network: `cargo test --test csharp -- --ignored`.

use std::fs;
use std::path::PathBuf;
use std::process::Command;

struct Project(PathBuf);

impl Project {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!("cat-csharp-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let project = Project(
            fs::canonicalize(std::env::temp_dir())
                .unwrap()
                .join(root.file_name().unwrap()),
        );
        let version = Command::new("dotnet").arg("--version").output().unwrap();
        let version = String::from_utf8(version.stdout).unwrap();
        let major = version.split('.').next().unwrap();
        project.write(
            "App/App.csproj",
            &format!("<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><TargetFramework>net{major}.0</TargetFramework></PropertyGroup></Project>"),
        );
        project.write(
            "App/Price.cs",
            "namespace App; public static class Price { public static int Of(int n) => n * 2; }",
        );
        project.write(
            "Tests/Tests.csproj",
            &format!(
                "<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><TargetFramework>net{major}.0</TargetFramework>\
                 <ImplicitUsings>enable</ImplicitUsings></PropertyGroup><ItemGroup>\
                 <PackageReference Include=\"Microsoft.NET.Test.Sdk\" Version=\"17.12.0\" />\
                 <PackageReference Include=\"xunit\" Version=\"2.9.2\" />\
                 <PackageReference Include=\"xunit.runner.visualstudio\" Version=\"2.8.2\" />\
                 <ProjectReference Include=\"../App/App.csproj\" /></ItemGroup></Project>"
            ),
        );
        project.write("Tests/Usings.cs", "global using Xunit;");
        project.write("Tests/PriceTests.cs", "namespace T; public class PriceTests { [Fact] public void Doubles() => Assert.Equal(Expected.Four, App.Price.Of(2)); }");
        project.write(
            "Tests/Expected.cs",
            "namespace T; static class Expected { public const int Four = 4; }",
        );
        project.write("Tests/CountTests.cs", "namespace T; public class CountTests { [Fact] public void SeesAll() => Assert.True(typeof(CountTests).Assembly.GetTypes().Length > 5); }");
        let filler = "// filler\n".repeat(20_000);
        for n in 0..8 {
            project.write(&format!("Tests/Other{n}Tests.cs"), &format!("{filler}namespace T; public class Other{n}Tests {{ [Fact] public void Holds() {{ }} }}"));
        }
        project
    }

    fn write(&self, path: &str, text: &str) {
        let path = self.0.join(path);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    /// Whether it passed, and all it printed.
    fn slice(&self, tests: &str) -> (bool, String) {
        let done = Command::new(env!("CARGO_BIN_EXE_cat-tool"))
            .args(["slice", "--", "dotnet", "test", "Tests", "--filter"])
            .arg(format!("FullyQualifiedName~{tests}"))
            .env("DOTNET_CLI_UI_LANGUAGE", "en")
            .current_dir(&self.0)
            .output()
            .unwrap();
        let text = [done.stdout, done.stderr].concat();
        (done.status.success(), String::from_utf8(text).unwrap())
    }
}

impl Drop for Project {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
#[ignore = "needs the .NET SDK and the network"]
fn a_slice_answers_as_the_whole_project_would_for_the_tests_asked_for() {
    let project = Project::new();
    let check = |tests: &str, passes: bool, says: &str| {
        let (passed, text) = project.slice(tests);
        assert_eq!(passed, passes, "{text}");
        assert!(text.contains(says), "expected {says:?} in {text}");
        text
    };
    let narrowed = "compiling the 3 of 12 files";
    check("PriceTests", true, narrowed);

    let app = "namespace App; public static class Price { public static int Of(int n) => n * 3; }";
    project.write("App/Price.cs", app);
    assert!(check("PriceTests", false, narrowed).contains("Failed!"));
    project.write("App/Price.cs", &app.replace('3', "2"));
    check("PriceTests", true, narrowed);

    let helper = "namespace T; static class Expected { public const int Four = 5; }";
    project.write("Tests/Expected.cs", helper);
    assert!(check("PriceTests", false, narrowed).contains("Failed!"));
    project.write("Tests/Expected.cs", &helper.replace('5', "4"));

    // A mistake of the author's own is reported once, without a second build.
    project.write(
        "Tests/Expected.cs",
        "namespace T; static class Expected { }",
    );
    let text = check("PriceTests", false, "error CS0117");
    assert!(!text.contains("running it as it is"), "{text}");
    project.write("Tests/Expected.cs", &helper.replace('5', "4"));

    // A mistake in a file left out isn't seen, and it says what it left out.
    project.write("Tests/Other1Tests.cs", "namespace T; broken");
    check("PriceTests", true, "the other 9 files were not compiled");
    project.write("Tests/Other1Tests.cs", "namespace T; class Other1Tests { }");

    // Another choice of tests compiles those, and nothing they rely on again.
    let app = || {
        let folder = project.0.join("App/obj/Debug");
        let built = fs::read_dir(folder).unwrap().flatten().next().unwrap();
        let built = fs::metadata(built.path().join("App.dll")).unwrap();
        built.modified().unwrap()
    };
    let before = app();
    check("Other2Tests", true, "compiling the 2 of 12 files");
    check("PriceTests", true, narrowed);
    assert_eq!(app(), before, "the application was compiled again");

    // Kept whole: this one counts the tests it was compiled with.
    check(
        "CountTests",
        true,
        "looks through the compiled tests themselves",
    );
    // An ordinary build after a slice is still the whole project.
    let all = Command::new("dotnet")
        .args(["test", "Tests"])
        .env("DOTNET_CLI_UI_LANGUAGE", "en")
        .current_dir(&project.0)
        .output()
        .unwrap();
    let text = String::from_utf8(all.stdout).unwrap();
    assert!(
        all.status.success() && text.contains("Passed:     9"),
        "{text}"
    );
}
