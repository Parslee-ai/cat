//! What one C# file declares and mentions, read from its text alone.
//!
//! Every doubt widens an answer: a name in a dead `#if` arm still counts, and
//! a word that may be a type is taken for one.

use std::collections::BTreeSet;

#[derive(Debug, PartialEq)]
enum Token {
    Word(String),
    Text(String),
    Mark(u8),
}

#[derive(Default, Debug)]
pub struct File {
    /// Types declared directly in a namespace: what other files can name.
    pub types: BTreeSet<String>,
    /// Extension methods, which are called without naming their class.
    pub extensions: BTreeSet<String>,
    pub mentions: BTreeSet<String>,
    /// What a test's full name can be made of, in lower case.
    pub labels: BTreeSet<String>,
    pub bases: BTreeSet<String>,
    /// xUnit collections it belongs to and defines, which are matched by text.
    pub joins: BTreeSet<String>,
    pub defines: BTreeSet<String>,
    /// Types whose assembly it inspects.
    pub inspects: BTreeSet<String>,
    /// It changes every other file: a global using or an assembly attribute.
    pub global: bool,
    /// It looks at whatever assembly it is compiled into.
    pub reflects: bool,
}

struct Lexer<'a> {
    text: &'a [u8],
    at: usize,
    tokens: Vec<Token>,
}

fn is_word(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_' || byte >= 0x80
}

impl Lexer<'_> {
    fn peek(&self, ahead: usize) -> u8 {
        self.text.get(self.at + ahead).copied().unwrap_or(0)
    }

    fn count(&self, byte: u8) -> usize {
        self.text[self.at.min(self.text.len())..]
            .iter()
            .take_while(|next| **next == byte)
            .count()
    }

    fn skip_line(&mut self) {
        while self.at < self.text.len() && self.peek(0) != b'\n' {
            self.at += 1;
        }
    }

    /// Reads code up to the end, or to the brace that closes an interpolation.
    fn code(&mut self, hole: bool) {
        let mut depth = 0;
        let mut line_start = true;
        while self.at < self.text.len() {
            let byte = self.peek(0);
            match byte {
                b'\n' => {
                    line_start = true;
                    self.at += 1;
                    continue;
                }
                b' ' | b'\t' | b'\r' => {
                    self.at += 1;
                    continue;
                }
                b'#' if line_start && !hole => self.skip_line(),
                b'/' if self.peek(1) == b'/' => self.skip_line(),
                b'/' if self.peek(1) == b'*' => {
                    self.at += 2;
                    while self.at < self.text.len()
                        && !(self.peek(0) == b'*' && self.peek(1) == b'/')
                    {
                        self.at += 1;
                    }
                    self.at += 2;
                }
                b'\'' => {
                    self.at += 1;
                    while self.at < self.text.len() && !matches!(self.peek(0), b'\'' | b'\n') {
                        self.at += if self.peek(0) == b'\\' { 2 } else { 1 };
                    }
                    self.at += 1;
                }
                b'"' | b'$' | b'@' if self.string() => {}
                _ if is_word(byte) => {
                    let start = self.at;
                    while is_word(self.peek(0)) {
                        self.at += 1;
                    }
                    let word = String::from_utf8_lossy(&self.text[start..self.at]);
                    self.tokens.push(Token::Word(word.into_owned()));
                }
                _ => {
                    if hole && byte == b'}' && depth == 0 {
                        return;
                    }
                    depth += i32::from(byte == b'{') - i32::from(byte == b'}');
                    self.tokens.push(Token::Mark(byte));
                    self.at += 1;
                }
            }
            line_start = false;
        }
    }

    /// Reads a string of any kind, if one starts here.
    fn string(&mut self) -> bool {
        let start = self.at;
        let (mut dollars, mut verbatim) = (0, false);
        while matches!(self.peek(0), b'$' | b'@') {
            dollars += usize::from(self.peek(0) == b'$');
            verbatim |= self.peek(0) == b'@';
            self.at += 1;
        }
        let quotes = self.count(b'"');
        if quotes == 0 {
            // `@name` is a name, and a lone mark is nothing.
            self.at = start + 1;
            return true;
        }
        let raw = quotes >= 3 && !verbatim;
        self.at += if raw { quotes } else { 1 };
        let mut content = Vec::new();
        while self.at < self.text.len() {
            let byte = self.peek(0);
            if byte == b'"' {
                let run = self.count(b'"');
                if raw && run < quotes {
                    self.at += run;
                } else if raw {
                    self.at += run;
                    break;
                } else if verbatim && run >= 2 {
                    self.at += 2;
                } else {
                    self.at += 1;
                    break;
                }
            } else if byte == b'\\' && !raw && !verbatim {
                self.at += 2;
            } else if byte == b'\n' && !raw && !verbatim {
                break;
            } else if byte == b'{' && dollars > 0 {
                let run = self.count(b'{');
                let opens = if raw { run >= dollars } else { run % 2 == 1 };
                self.at += run;
                if opens {
                    self.code(true);
                    self.at += if raw { dollars } else { 1 };
                }
            } else {
                content.push(byte);
                self.at += 1;
            }
        }
        let content = String::from_utf8_lossy(&content).into_owned();
        self.tokens.push(Token::Text(content));
        true
    }
}

fn word(token: Option<&Token>) -> Option<&str> {
    match token {
        Some(Token::Word(word)) => Some(word),
        _ => None,
    }
}

fn mark(token: Option<&Token>, byte: u8) -> bool {
    token == Some(&Token::Mark(byte))
}

/// The text of a call's arguments, `open` being its parenthesis.
fn arguments(tokens: &[Token], open: usize) -> String {
    let mut depth = 0;
    let mut text = String::new();
    for token in &tokens[open..] {
        depth -= i32::from(token == &Token::Mark(b')'));
        match token {
            _ if depth == 0 => {}
            Token::Word(word) => text += word,
            Token::Text(content) => text += &format!("\"{content}\""),
            Token::Mark(byte) => text.push(char::from(*byte)),
        }
        depth += i32::from(token == &Token::Mark(b'('));
        if depth == 0 {
            break;
        }
    }
    text
}

/// The name before a parenthesis, past any type parameters.
fn called(tokens: &[Token], open: usize) -> Option<&str> {
    let mut at = open.checked_sub(1)?;
    if mark(tokens.get(at), b'>') {
        let mut depth = 0;
        loop {
            depth += i32::from(mark(tokens.get(at), b'>')) - i32::from(mark(tokens.get(at), b'<'));
            at = at.checked_sub(1)?;
            if depth == 0 {
                break;
            }
        }
    }
    word(tokens.get(at))
}

pub fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|c: char| !(c.is_alphanumeric() || c == '_'))
        .filter(|word| !word.is_empty())
}

pub fn read(text: &str) -> File {
    let mut lexer = Lexer {
        text: text.trim_start_matches('\u{feff}').as_bytes(),
        at: 0,
        tokens: Vec::new(),
    };
    lexer.code(false);
    let tokens = lexer.tokens;
    let mut file = File::default();
    // For each open brace, whether it belongs to a namespace.
    let mut open: Vec<bool> = Vec::new();
    let mut namespace = false;
    let mut initializer = false;
    for (at, token) in tokens.iter().enumerate() {
        let before = at.checked_sub(1).and_then(|at| tokens.get(at));
        let after = tokens.get(at + 1);
        match token {
            Token::Mark(b'{') => open.push(std::mem::take(&mut namespace)),
            Token::Mark(b'}') => {
                open.pop();
            }
            Token::Mark(b';') => namespace = false,
            Token::Text(content) => {
                // A type named in a string: `Tests.Ordering.ByName`.
                let mut parts = content.split('.');
                if content.contains('.')
                    && parts.all(|part| !part.is_empty() && part.bytes().all(is_word))
                {
                    file.mentions
                        .extend(content.rsplit('.').next().map(String::from));
                }
            }
            Token::Word(name) => {
                file.mentions.insert(name.clone());
                if namespace {
                    file.labels.insert(name.to_lowercase());
                }
                let member = mark(before, b'.');
                if !member && (mark(after, b'(') || mark(after, b'<')) {
                    file.labels.insert(name.to_lowercase());
                }
                match name.as_str() {
                    "namespace" => namespace = true,
                    "class" | "struct" | "interface" | "enum" | "record" | "delegate"
                        if !member =>
                    {
                        declare(&tokens, at, open.iter().all(|space| *space), &mut file);
                    }
                    "using" if word(before) == Some("global") => {
                        file.global = true;
                        let alias = tokens[at..]
                            .iter()
                            .take_while(|token| **token != Token::Mark(b';'))
                            .filter_map(|token| word(Some(token)));
                        file.reflects |= alias.into_iter().any(acts_unnamed);
                    }
                    "assembly" | "module" if mark(before, b'[') && mark(after, b':') => {
                        file.global = true;
                    }
                    name if acts_unnamed(name) => initializer = true,
                    // Its operators and properties are used without a call.
                    "extension" if mark(after, b'(') || mark(after, b'<') => file.global = true,
                    "this" if word(after).is_some() || mark(after, b'(') => {
                        // Back to the parenthesis it is in, past any attribute.
                        let mut depth = 0;
                        let open = (0..at).rev().find(|at| {
                            depth += i32::from(mark(tokens.get(*at), b')'));
                            depth -= i32::from(mark(tokens.get(*at), b'('));
                            depth < 0
                        });
                        file.extensions
                            .extend(open.and_then(|at| called(&tokens, at)).map(String::from));
                    }
                    "Collection" | "CollectionAttribute" if mark(after, b'(') => {
                        file.joins.insert(arguments(&tokens, at + 1));
                    }
                    "CollectionDefinition" | "CollectionDefinitionAttribute"
                        if mark(after, b'(') =>
                    {
                        // Only the name: options may follow it.
                        let text = arguments(&tokens, at + 1);
                        file.defines
                            .insert(text.split(',').next().unwrap_or_default().into());
                    }
                    "GetTypes" | "DefinedTypes" | "ExportedTypes" | "Assemblies"
                    | "DependencyContext"
                        if !of_type(&tokens, at) =>
                    {
                        file.reflects = true;
                    }
                    "Load" | "LoadFrom" | "LoadFile"
                        if member && at >= 2 && word(tokens.get(at - 2)) == Some("Assembly") =>
                    {
                        file.reflects |= !discarded(&tokens, at);
                    }
                    "GetType" if member && at >= 2 && word(tokens.get(at - 2)) == Some("Type") => {
                        file.reflects = true;
                    }
                    "Assembly" | "Module" if member && at >= 2 => inspect(&tokens, at, &mut file),
                    // `GetExecutingAssembly()`, `FromAssemblyOf<X>()` and the like, but not
                    // a method of that kind of name being declared: its body is read too.
                    _ if name.contains("Assembl")
                        && word(before) != Some("void")
                        && (mark(after, b'(') || mark(after, b'<')) =>
                    {
                        let close = if mark(after, b'(') { b')' } else { b'>' };
                        let named: Vec<String> = tokens[at + 2..]
                            .iter()
                            .take_while(|token| **token != Token::Mark(close))
                            .filter_map(|token| word(Some(token)))
                            .map(String::from)
                            .collect();
                        file.reflects |= named.is_empty();
                        file.inspects.extend(named);
                    }
                    _ => {}
                }
            }
            Token::Mark(_) => {}
        }
    }
    file.global |= initializer;
    file
}

/// Whether an attribute acts on code that never names what carries it. Behind a
/// global alias, the files that use it can't be told apart.
fn acts_unnamed(attribute: &str) -> bool {
    let name = attribute.strip_suffix("Attribute").unwrap_or(attribute);
    matches!(name, "ModuleInitializer" | "InterceptsLocation")
}

/// Whether this asks something of `X.Assembly` or `X.Module`, which are read
/// on their own and say which assembly it is.
fn of_type(tokens: &[Token], at: usize) -> bool {
    at >= 2 && matches!(word(tokens.get(at - 2)), Some("Assembly" | "Module"))
}

/// Whether `Assembly.Load(...)` is a whole statement. It then only loads, and
/// nothing is asked of what it returned.
fn discarded(tokens: &[Token], at: usize) -> bool {
    let close = |open: usize| {
        let mut depth = 0;
        (open..tokens.len()).find(|at| {
            depth += i32::from(mark(tokens.get(*at), b'('));
            depth -= i32::from(mark(tokens.get(*at), b')'));
            depth == 0
        })
    };
    if !mark(tokens.get(at + 1), b'(')
        || !close(at + 1).is_some_and(|end| mark(tokens.get(end + 1), b';'))
    {
        return false;
    }
    let Some(before) = at.checked_sub(3) else {
        return false;
    };
    // `foreach (...) Assembly.Load(x);`, but not the cast in `y = (T)Assembly.Load(x);`.
    let loop_header = || {
        (0..before)
            .rev()
            .filter(|open| mark(tokens.get(*open), b'('))
            .find(|open| close(*open) == Some(before))
            .and_then(|open| word(tokens.get(open.checked_sub(1)?)))
            .is_some_and(|name| matches!(name, "foreach" | "for" | "while" | "if"))
    };
    matches!(tokens.get(before), Some(Token::Mark(b';' | b'{' | b'}')))
        || mark(tokens.get(before), b')') && loop_header()
}

/// `typeof(X).Assembly` looks at the assembly holding X, and any other
/// `.Assembly` at one the text doesn't name. Comparing it, or asking where or
/// what it is, doesn't depend on what else was compiled into it.
fn inspect(tokens: &[Token], at: usize, file: &mut File) {
    let equality = |at: Option<usize>| {
        let mark_at = |at: usize| mark(tokens.get(at), b'=') || mark(tokens.get(at), b'!');
        at.is_some_and(|at| at > 0 && mark(tokens.get(at), b'=') && mark_at(at - 1))
    };
    let asked = word(tokens.get(at + 2)).filter(|_| mark(tokens.get(at + 1), b'.'));
    if equality(Some(at + 2)) || matches!(asked, Some("Location" | "FullName" | "GetName")) {
        return;
    }
    let owner = at - 2;
    if !mark(tokens.get(owner), b')') {
        let start = (0..owner).rev().find(|at| {
            !(mark(tokens.get(*at), b'.')
                || mark(tokens.get(*at), b'?')
                || word(tokens.get(*at)).is_some())
        });
        file.reflects |= word(tokens.get(owner)) != Some("AttributeTargets") && !equality(start);
        return;
    }
    let mut depth = 0;
    let open = (0..=owner).rev().find(|at| {
        depth += i32::from(mark(tokens.get(*at), b')'));
        depth -= i32::from(mark(tokens.get(*at), b'('));
        depth == 0
    });
    match open.map(|open| (open, called(tokens, open))) {
        Some((open, Some("typeof"))) => {
            if !equality(open.checked_sub(2)) {
                let names = (open..owner).filter_map(|at| word(tokens.get(at)));
                file.inspects.extend(names.map(String::from));
            }
        }
        _ => file.reflects = true,
    }
}

fn declare(tokens: &[Token], at: usize, top: bool, file: &mut File) {
    let mut name_at = at + 1;
    if word(tokens.get(at)) == Some("delegate") {
        let Some(open) = (at..tokens.len())
            .take_while(|at| !mark(tokens.get(*at), b';') && !mark(tokens.get(*at), b'{'))
            .find(|at| mark(tokens.get(*at), b'('))
        else {
            return;
        };
        if let (true, Some(name)) = (top, called(tokens, open)) {
            file.types.insert(name.into());
        }
        return;
    }
    if matches!(word(tokens.get(name_at)), Some("class" | "struct")) {
        name_at += 1;
    }
    let Some(name) = word(tokens.get(name_at)) else {
        return;
    };
    file.labels.insert(name.to_lowercase());
    if top {
        file.types.insert(name.into());
    }
    let mut based = false;
    for token in &tokens[name_at + 1..] {
        match token {
            Token::Mark(b'{' | b';') => break,
            Token::Mark(b':') => based = true,
            Token::Word(name) if based => {
                file.bases.insert(name.clone());
            }
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn set(names: &[&str]) -> BTreeSet<String> {
        names.iter().map(|name| (*name).to_string()).collect()
    }

    #[test]
    fn only_types_other_files_can_name_are_types() {
        let file = read(
            "namespace A.B { public partial class Outer<T> : Base, IThing where T : class { class Inner { } } \
             record struct Point(int X); enum Kind { One } delegate Task<int> Work<T>(T x); }",
        );
        assert_eq!(file.types, set(&["Outer", "Point", "Kind", "Work"]));
        assert!(file.bases.contains("Base") && file.bases.contains("IThing"));
        assert!(file.labels.contains("inner") && file.labels.contains("a"));
        let file = read("namespace A.B;\nclass First { void M() { } }\ninterface ISecond { }");
        assert_eq!(file.types, set(&["First", "ISecond"]));
    }

    #[test]
    fn text_and_comments_name_nothing_but_interpolated_code_does() {
        let file = read(
            "#region don't\nclass T { // Gone\n /* Gone */ char q = '\"'; string s = \"Gone \\\" Gone\"; \
             string v = @\"Gone \"\"Gone\\\"; string i = $\"Gone {Kept.Name:N2} {{Gone}}\"; \
             string r = \"\"\"Gone \"Gone\" \"\"\"; string rr = $$\"\"\"{Gone} {{Also}} \"\"\"; After x; }",
        );
        assert!(!file.mentions.contains("Gone"), "{:?}", file.mentions);
        for name in ["Kept", "Also", "After"] {
            assert!(file.mentions.contains(name), "{name} {:?}", file.mentions);
        }
    }

    #[test]
    fn what_is_found_without_being_named_is_noticed() {
        let file = read(
            "static class E { static int Twice<T>(this T x) => F(this, 1); static void G([At(1)] this int y) { } }",
        );
        assert_eq!(file.extensions, set(&["Twice", "G"]));
        assert!(read("static class E { extension(int x) { int Half => 1; } }").global);
        for hidden in [
            "class A { [ModuleInitializer] void M() { } }",
            "class A { [System.Runtime.CompilerServices.ModuleInitializerAttribute] void M() { } }",
            "[assembly: X] class A { [ModuleInitializer] void M() { } }",
            "using Boot = N.ModuleInitializerAttribute; class A { [Boot] void M() { } }",
        ] {
            let file = read(hidden);
            assert!(file.global && !file.reflects, "{hidden}");
        }
        assert!(read("global using Boot = N.ModuleInitializerAttribute;").reflects);
        assert!(read("global using X;").global);
        assert!(read("[assembly: X]").global);
        assert!(!read("using X; class A { }").global);
        assert!(
            read("[TestCaseOrderer(\"Tests.ByName\", \"Tests\")] class A { }")
                .mentions
                .contains("ByName")
        );
        let joined = read("[Collection(\"db\")] class A { }");
        let defined =
            read("[CollectionDefinition(\"db\", DisableParallelization = true)] class B { }");
        assert_eq!(joined.joins.len(), 1);
        assert!(joined
            .joins
            .iter()
            .all(|name| defined.defines.contains(name.trim_end_matches(')'))
                || defined.defines.contains(name)));
    }

    #[test]
    fn a_test_that_inspects_its_own_assembly_is_noticed() {
        assert!(read("class A { x = Assembly.GetExecutingAssembly(); }").reflects);
        assert!(read("class A { x = this.GetType().Assembly; }").reflects);
        assert!(read("class A { x = type.Assembly.GetTypes(); }").reflects);
        assert!(read("class A { x = info?.Assembly; }").reflects);
        assert!(read("class A { x = found.GetTypes(); }").reflects);
        assert!(read("class A { x = AppDomain.CurrentDomain.GetAssemblies(); }").reflects);
        assert!(read("class A { x = Assembly.Load(\"Tests\"); }").reflects);
        for scan in [
            "class A { x = typeof(N.Program).Module.GetTypes(); }",
            "class A { x.FromAssemblyOf<N.Program>(); }",
            "class A { x = Assembly.GetAssembly(typeof(N.Program)); }",
        ] {
            let file = read(scan);
            assert!(
                !file.reflects && file.inspects.contains("Program"),
                "{scan}"
            );
        }
        for harmless in [
            "a.Assembly != typeof(A).Assembly",
            "typeof(A).Assembly == a?.b.Assembly",
            "typeof(A).Assembly.Location",
            "[AttributeUsage(AttributeTargets.Assembly)]",
        ] {
            let file = read(&format!("class A {{ {harmless}; }}"));
            assert!(!file.reflects && file.inspects.is_empty(), "{harmless}");
        }
        for loads in [
            "{ Assembly.Load(name); }",
            "{ a(); Assembly.LoadFrom(Path.Combine(a, b)); }",
            "{ foreach (var p in a.Split(c)) Assembly.Load(AssemblyName.GetAssemblyName(p)); }",
        ] {
            let file = read(&format!("class A {{ void M() {loads} }}"));
            assert!(!file.reflects, "{loads}");
        }
        // A whole file of this shape stopped every slice in one project.
        let preload = read(
            r#"using System.Reflection;
            namespace N;
            internal static class Preload
            {
                [ModuleInitializer]
                internal static void LoadEveryAssemblyFirst()
                {
                    var trusted = (string)AppContext.GetData("TRUSTED_PLATFORM_ASSEMBLIES")!;
                    foreach (var path in trusted.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries))
                        Assembly.Load(AssemblyName.GetAssemblyName(path));
                }
            }"#,
        );
        assert!(preload.global && !preload.reflects);
        assert_eq!(preload.inspects, set(&["path"]));
        assert!(
            read("class A { void ScanAssembly() { x = Assembly.GetExecutingAssembly(); } }")
                .reflects
        );
        for asks in [
            "{ var a = (object)Assembly.Load(name); }",
            "{ return Assembly.Load(name); }",
            "{ Assembly.Load(name).GetName(); }",
            "{ Assembly.Load(name)?.Scan(); }",
            "{ Use(Assembly.Load(name)); }",
            "{ foreach (var t in Assembly.Load(name).Scan()) a(); }",
            "=> Assembly.Load(name);",
            "{ foreach (var p in b) Assembly.Load(p); AppDomain.CurrentDomain.GetAssemblies(); }",
        ] {
            let file = read(&format!("class A {{ object M() {asks} }}"));
            assert!(file.reflects, "{asks}");
        }
        let file = read("class A { x = typeof(N.Program).Assembly; }");
        assert_eq!(
            (file.reflects, file.inspects),
            (false, set(&["N", "Program"]))
        );
    }
}
