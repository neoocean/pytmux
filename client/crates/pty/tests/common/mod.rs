//! 픽스처만 읽는 작은 JSON 읽개. 이 크레이트는 의존이 없고(새로 들이면 Cargo.lock 이 움직인다)
//! 읽는 것은 우리 생성기가 쓴 파일뿐이라, 모르는 꼴은 패닉으로 시끄럽게 실패한다.

#[derive(Clone, Debug, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    Num(i64),
    Str(String),
    List(Vec<Json>),
    Object(Vec<(String, Json)>),
}

impl Json {
    pub fn parse(text: &str) -> Json {
        let mut p = Parser {
            s: text.chars().collect(),
            i: 0,
        };
        let v = p.value();
        p.blank();
        assert_eq!(p.i, p.s.len(), "뒤에 남은 글자");
        v
    }

    pub fn get(&self, key: &str) -> &Json {
        let found = self.object().iter().find(|(k, _)| k == key);
        &found.unwrap_or_else(|| panic!("칸이 없다: {key}")).1
    }

    pub fn object(&self) -> &[(String, Json)] {
        match self {
            Json::Object(v) => v,
            v => panic!("객체가 아니다: {v:?}"),
        }
    }

    pub fn list(&self) -> Vec<Json> {
        match self {
            Json::List(v) => v.clone(),
            v => panic!("목록이 아니다: {v:?}"),
        }
    }

    pub fn str(&self) -> &str {
        match self {
            Json::Str(s) => s,
            v => panic!("문자열이 아니다: {v:?}"),
        }
    }

    pub fn num(&self) -> u32 {
        match self {
            Json::Num(n) => u32::try_from(*n).unwrap(),
            v => panic!("수가 아니다: {v:?}"),
        }
    }

    pub fn bool(&self) -> bool {
        match self {
            Json::Bool(b) => *b,
            v => panic!("참거짓이 아니다: {v:?}"),
        }
    }

    pub fn opt(&self) -> Option<&Json> {
        (*self != Json::Null).then_some(self)
    }
}

struct Parser {
    s: Vec<char>,
    i: usize,
}

impl Parser {
    fn blank(&mut self) {
        while self.s.get(self.i).is_some_and(|c| c.is_whitespace()) {
            self.i += 1;
        }
    }

    fn peek(&mut self) -> char {
        self.blank();
        self.s[self.i]
    }

    fn eat(&mut self, c: char) {
        assert_eq!(self.peek(), c, "{}번째 글자", self.i);
        self.i += 1;
    }

    fn word(&mut self, w: &str, v: Json) -> Json {
        w.chars().for_each(|c| self.eat(c));
        v
    }

    /// 쉼표로 나뉜 것들을 `close` 까지.
    fn items<T>(&mut self, close: char, mut one: impl FnMut(&mut Self) -> T) -> Vec<T> {
        self.i += 1;
        let mut out = vec![];
        while self.peek() != close {
            if !out.is_empty() {
                self.eat(',');
            }
            out.push(one(self));
        }
        self.i += 1;
        out
    }

    fn value(&mut self) -> Json {
        match self.peek() {
            'n' => self.word("null", Json::Null),
            't' => self.word("true", Json::Bool(true)),
            'f' => self.word("false", Json::Bool(false)),
            '"' => Json::Str(self.string()),
            '[' => Json::List(self.items(']', Self::value)),
            '{' => Json::Object(self.items('}', |p| {
                p.blank();
                let k = p.string();
                p.eat(':');
                (k, p.value())
            })),
            _ => {
                let start = self.i;
                while matches!(self.s[self.i], '-' | '0'..='9') {
                    self.i += 1;
                }
                let n: String = self.s[start..self.i].iter().collect();
                Json::Num(n.parse().unwrap())
            }
        }
    }

    fn string(&mut self) -> String {
        self.i += 1;
        let mut out = String::new();
        loop {
            let c = self.s[self.i];
            self.i += 1;
            match c {
                '"' => return out,
                '\\' => {
                    let e = self.s[self.i];
                    self.i += 1;
                    out.push(match e {
                        'n' => '\n',
                        't' => '\t',
                        'r' => '\r',
                        '"' | '\\' | '/' => e,
                        'u' => {
                            let hex: String = self.s[self.i..self.i + 4].iter().collect();
                            self.i += 4;
                            char::from_u32(u32::from_str_radix(&hex, 16).unwrap()).unwrap()
                        }
                        _ => panic!("모르는 이스케이프: {e}"),
                    });
                }
                c => out.push(c),
            }
        }
    }
}
