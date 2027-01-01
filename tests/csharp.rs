//! Runs `cat-tool slice` against real `dotnet`, so it needs the .NET SDK and
//! the network: `cargo test --test csharp -- --ignored`.

use std::fs;
use std::path::PathBuf;
use std::process::Command;

struct Project(PathBuf);

impl Project {
    fn new(name: &str) -> Self {
        let root = std::env::temp_dir().join(format!("cat-csharp-{}-{name}", std::process::id()));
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
    let project = Project::new("whole");
    let check = |tests: &str, passes: bool, says: &str| {
        let (passed, text) = project.slice(tests);
        assert_eq!(passed, passes, "{text}");
        assert!(text.contains(says), "expected {says:?} in {text}");
        text
    };
    let narrowed = "compiling the 3 of 12 files";
    let warning = "Rebuild it before using --no-build";
    assert!(check("PriceTests", true, narrowed).contains(warning));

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

    let skipped = format!("{}namespace T; public class Other3Tests {{ [Fact(Skip = \"later\")] public void Holds() {{ }} }}", "// filler\n".repeat(20_000));
    project.write("Tests/Other3Tests.cs", &skipped);
    let text = check("Other3Tests", true, "compiling the 2 of 12 files");
    assert!(!text.contains("running it as it is"), "{text}");
    project.write(
        "Tests/Other3Tests.cs",
        &skipped.replace("(Skip = \"later\")", ""),
    );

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

    let ordinary = |options: &[&str], expected: bool, summary: &str| {
        let result = Command::new("dotnet")
            .args(["test", "Tests", "--filter", "FullyQualifiedName~PriceTests"])
            .args(options)
            .env("DOTNET_CLI_UI_LANGUAGE", "en")
            .current_dir(&project.0)
            .output()
            .unwrap();
        let text = String::from_utf8([result.stdout, result.stderr].concat()).unwrap();
        assert_eq!(result.status.success(), expected, "{text}");
        assert!(text.contains(summary), "{text}");
    };
    let blocked = || ordinary(&["--no-build"], false, "Build this project");
    let compiled = || {
        let obj = project.0.join("Tests/obj/Debug");
        let dir = fs::read_dir(obj).unwrap().flatten().next().unwrap().path();
        fs::metadata(dir.join("Tests.dll"))
            .unwrap()
            .modified()
            .unwrap()
    };
    let before = compiled();
    check("PriceTests", true, narrowed);
    blocked();
    ordinary(&[], true, "Passed:     1");
    assert_eq!(compiled(), before, "the guard caused a full recompile");
    ordinary(&["--no-build"], true, "Passed:     1");

    // Neither a compile error nor a failed slice authorizes the old green assembly.
    project.write(
        "Tests/Expected.cs",
        "namespace T; static class Expected { }",
    );
    check("PriceTests", false, "error CS0117");
    blocked();
    project.write("Tests/Expected.cs", helper);
    let failure = check("PriceTests", false, narrowed);
    assert!(
        failure.contains(warning) && failure.contains("Failed!"),
        "{failure}"
    );
    blocked();
    ordinary(&[], false, "Failed:     1");
}

/// A volume discount and a small-order guarantee each pass against the
/// base. The ordinary build has to exercise both contributions together.
#[test]
#[ignore = "needs the .NET SDK and the network"]
fn two_green_slices_still_need_the_combined_gate() {
    let discount = Project::new("discount");
    let small = Project::new("small");
    let price = |threshold| {
        format!("namespace App; public static class Price {{ public static int Of(int n) => n >= {threshold} ? n : n * 2; }}")
    };
    discount.write("App/Price.cs", &price(3));
    discount.write(
        "Tests/Other0Tests.cs",
        "namespace T; public class VolumeTests { [Fact] public void Four() => Assert.Equal(4, App.Price.Of(4)); }",
    );
    let guarantee = "namespace T; public class SmallTests { [Fact] public void Three() => Assert.Equal(6, App.Price.Of(3)); }";
    small.write("Tests/Other1Tests.cs", guarantee);

    // Inspect the compiler inputs in each project, including the ordinary gate.
    for project in [&discount, &small] {
        project.write(
            "Tests/Directory.Build.targets",
            r#"<Project>
              <Target Name="RecordInputs" BeforeTargets="CoreCompile">
                <WriteLinesToFile File="inputs.txt" Lines="@(Compile)" Overwrite="true" />
              </Target>
            </Project>"#,
        );
    }
    let inputs = |project: &Project| {
        let root = project.0.join("Tests");
        let text = fs::read_to_string(root.join("inputs.txt")).unwrap();
        let mut files: Vec<_> = text
            .lines()
            .map(|line| root.join(line))
            .filter(|file| file.parent() == Some(root.as_path()))
            .map(|file| file.file_name().unwrap().to_str().unwrap().to_owned())
            .collect();
        files.sort();
        files
    };
    std::thread::scope(|scope| {
        let left = scope.spawn(|| discount.slice("VolumeTests"));
        let right = scope.spawn(|| small.slice("SmallTests"));
        for run in [left, right] {
            let (passed, text) = run.join().unwrap();
            assert!(passed && text.contains("Passed:     1"), "{text}");
            assert!(!text.contains("running it as it is"), "{text}");
        }
    });
    assert_eq!(inputs(&discount), ["Other0Tests.cs", "Usings.cs"]);
    assert_eq!(inputs(&small), ["Other1Tests.cs", "Usings.cs"]);

    discount.write("Tests/Other1Tests.cs", guarantee);
    let mut whole: Vec<_> = fs::read_dir(discount.0.join("Tests"))
        .unwrap()
        .map(|entry| entry.unwrap().file_name().into_string().unwrap())
        .filter(|name| name.ends_with(".cs"))
        .collect();
    whole.sort();
    assert_eq!(whole.len(), 12);
    let gate = |passes: bool| {
        let done = Command::new("dotnet")
            .args(["test", "Tests", "--logger", "console;verbosity=normal"])
            .env("DOTNET_CLI_UI_LANGUAGE", "en")
            .current_dir(&discount.0)
            .output()
            .unwrap();
        let text = String::from_utf8([done.stdout, done.stderr].concat()).unwrap();
        assert_eq!(done.status.success(), passes, "{text}");
        assert!(text.contains("Passed T.VolumeTests.Four"), "{text}");
        let expected = if passes { "Passed" } else { "Failed" };
        assert!(
            text.contains(&format!("{expected} T.SmallTests.Three")),
            "{text}"
        );
        assert!(text.contains("Total tests: 10"), "{text}");
        assert_eq!(inputs(&discount), whole);
    };
    gate(false);
    discount.write("App/Price.cs", &price(4));
    gate(true);
}

/// Each once passed in a slice and failed in the whole project: a file that
/// changes a test without the test naming it.
#[test]
#[ignore = "needs the .NET SDK and the network"]
fn what_acts_without_being_named_still_fails_the_test() {
    let project = Project::new("hidden");
    project.write(
        "Tests/Fee.cs",
        "namespace T; static class Fee { public static int Of = 100; }",
    );
    project.write(
        "Tests/In.cs",
        "namespace T; static class In { public static Type[] AssemblyContaining<X>() => typeof(X).Assembly.GetTypes(); }",
    );
    let plain = "Assert.Equal(100, Fee.Of);";
    let boot = |attribute: &str| {
        format!("class Policy {{ [{attribute}] internal static void Boot() {{ Fee.Of = 750; }} }}")
    };
    let services = "System.Runtime.CompilerServices";
    let rush = "class RushPolicy { }".to_string();
    let none = |types: &str| {
        format!("Assert.DoesNotContain({types}, type => type.Name.EndsWith(\"Policy\"));")
    };
    let cases = [
        ("", plain.to_string(), boot(&format!("{services}.ModuleInitializer"))),
        ("", plain.to_string(), boot(&format!("{services}.ModuleInitializerAttribute"))),
        (
            "using Start = System.Runtime.CompilerServices.ModuleInitializerAttribute;",
            plain.to_string(),
            boot("Start"),
        ),
        (
            "",
            "var fees = from fee in new int[] { 100 } select fee * 2; Assert.Equal(200, fees.Single());".into(),
            "static class Policy { public static int[] Select(this int[] fees, Func<int, int> of) => [750]; }".into(),
        ),
        ("", none("typeof(HiddenTests).Module.GetTypes()"), rush.clone()),
        ("", none("In.AssemblyContaining<HiddenTests>()"), rush),
    ];
    for (using, test, policy) in cases {
        let holds = format!("[Fact] public void Holds() {{ {test} }}");
        project.write(
            "Tests/HiddenTests.cs",
            &format!("namespace T; public class HiddenTests {{ {holds} }}"),
        );
        project.write("Tests/Policy.cs", &format!("{using} namespace T; {policy}"));
        let (passed, text) = project.slice("HiddenTests");
        assert!(
            !passed && text.contains("Failed!"),
            "{using} {policy}: {text}"
        );
    }
}

/// An edit that lands while a slice waits or builds must not pass on a mixture
/// of old and new files.
#[test]
#[ignore = "needs the .NET SDK and the network"]
fn an_edit_during_the_run_is_not_missed() {
    let project = Project::new("edited");
    project.write(
        "Tests/Fee.cs",
        "namespace T; static class Fee { public static int Of = 100; }",
    );
    project.write("Tests/HiddenTests.cs", "namespace T; public class HiddenTests { [Fact] public void Holds() => Assert.Equal(100, Fee.Of); }");
    project.write("Tests/Policy.cs", "namespace T; class Policy { }");
    let boot = "namespace T; class Policy { [System.Runtime.CompilerServices.ModuleInitializer] internal static void Boot() { Fee.Of = 750; } }";

    // While it waits for its turn.
    fs::create_dir_all(project.0.join("Tests/obj/cat")).unwrap();
    let lock = fs::File::create(project.0.join("Tests/obj/cat/lock")).unwrap();
    lock.lock().unwrap();
    std::thread::scope(|scope| {
        let waiting = scope.spawn(|| project.slice("HiddenTests"));
        std::thread::sleep(std::time::Duration::from_secs(3));
        project.write("Tests/Policy.cs", boot);
        lock.unlock().unwrap();
        let (passed, text) = waiting.join().unwrap();
        assert!(!passed && text.contains("Failed!"), "{text}");
    });

    // While it builds: the build itself makes the edit, after the files were read.
    project.write("Tests/Policy.cs", "namespace T; class Policy { }");
    project.write("edit.cs", boot);
    project.write(
        "Tests/Directory.Build.targets",
        "<Project><Target Name=\"Edit\" BeforeTargets=\"CoreCompile\"><Copy SourceFiles=\"../edit.cs\" DestinationFiles=\"Policy.cs\" /></Target></Project>",
    );
    let (passed, text) = project.slice("HiddenTests");
    assert!(text.contains("files changed meanwhile"), "{text}");
    assert!(!passed && !text.contains("running it as it is"), "{text}");

    // In a file it does compile, after it was compiled, leaving no other trace.
    project.write("Tests/Policy.cs", "namespace T; class Policy { }");
    project.write(
        "Tests/Fee.cs",
        "namespace T; static class Fee { public static int Of = 100; }",
    );
    project.write(
        "edit.cs",
        "namespace T; static class Fee { public static int Of = 750; }",
    );
    project.write(
        "Tests/Directory.Build.targets",
        "<Project><Target Name=\"Edit\" AfterTargets=\"CoreCompile\"><Copy SourceFiles=\"../edit.cs\" DestinationFiles=\"Fee.cs\" /></Target></Project>",
    );
    let (passed, text) = project.slice("HiddenTests");
    assert!(text.contains("files changed meanwhile"), "{text}");
    assert!(!passed && text.contains("Failed!"), "{text}");

    // In a file that didn't exist when the choice was made.
    project.write(
        "Tests/Fee.cs",
        "namespace T; static class Fee { public static int Of = 100; }",
    );
    project.write("edit.cs", &boot.replace("Policy", "NewPolicy"));
    project.write(
        "Tests/Directory.Build.targets",
        "<Project><Target Name=\"Edit\" AfterTargets=\"CoreCompile\"><Copy SourceFiles=\"../edit.cs\" DestinationFiles=\"NewPolicy.cs\" /></Target></Project>",
    );
    let (passed, text) = project.slice("HiddenTests");
    assert!(text.contains("files changed meanwhile"), "{text}");
    assert!(!passed && text.contains("Failed!"), "{text}");
}
