// 화면 속 외국어를 영상 안에서 한국어로 바꾸기 위한 도구 (macOS Vision/AppKit/CoreText). server/burnin.py가 부른다.
//   burnkit analyze <frame.jpg> [en-US,ja-JP]
//     → JSON: 글자 줄마다 {text, conf, x,y,w,h (1920×1080 px), bg[rgb], fg[rgb], solid, ink[x0,y0,x1,y1], cap[top,base], dens}
//        bg = 줄 안에서 가장 흔한 색, fg = 배경과 확실히 다른 픽셀 평균, solid = 배경·글자색에 가까운 픽셀 비율
//        (단색 띠 위 그래픽 글자면 높고, 사진·장면 속 글자면 낮다)
//        ink = 글자 픽셀이 실제로 닿는 범위 (인식 상자 밖으로 삐져나온 획·악센트까지, 테두리·다른 그래픽 앞에서 멈춤)
//        cap = 대문자 높이 띠 (위 끝 ~ 기준선), dens = 그 띠 안 글자 픽셀 비율 (굵기·선명도: 흐려지는 중이면 0에 가깝다)
//        lead = [글머리표 끝 x, 첫 글자 시작 x] (맨 앞이 글머리표처럼 보일 때만, 아니면 빈 배열)
//   burnkit overlay <blocks.json> <out.png>
//     → 1920×1080 투명 PNG. 모든 줄 자리(fill)를 배경색으로 지운 뒤, 번역문을 줄 자리 너비 비율대로 빠짐없이 나눠
//        원문 대문자 높이·글자색·굵기로 그 띠 가운데에 그린다 (넘치면 옆으로 좁히고, 그래도 넘치면 줄임).
//     blocks.json = [{"slots": [{"x","y","w","h","bg","fill":[x,y,w,h]}], "fg": [r,g,b], "dens": 0~1, "ko": "..."}]
//   burnkit translate <en|ja>
//     → 상주: 표준입력 한 줄 = 문장 JSON 배열, 표준출력 한 줄 = 한국어 번역 JSON 배열.
//        macOS 내장 번역(기기 안, 무료·무제한). 언어팩이 없으면 종료 코드 3
//        (시스템 설정 → 일반 → 언어 및 지역 → 번역 언어).
// 빌드: scripts/build-ocr.sh
import AppKit
import CoreText
import Foundation
import Translation
import Vision
import simd

let W = 1920, H = 1080
typealias RGB = SIMD3<Double>

func l1(_ a: RGB, _ b: RGB) -> Double { simd_abs(a - b).sum() }

func analyze(_ path: String, _ langs: [String]) {
    let cg = NSImage(contentsOfFile: path)!.cgImage(forProposedRect: nil, context: nil, hints: nil)!
    let pw = cg.width, ph = cg.height
    var buf = [UInt8](repeating: 0, count: pw * ph * 4)
    buf.withUnsafeMutableBytes { p in
        CGContext(data: p.baseAddress, width: pw, height: ph, bitsPerComponent: 8, bytesPerRow: pw * 4,
                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
            .draw(cg, in: CGRect(x: 0, y: 0, width: pw, height: ph))
    }
    let sx = Double(pw) / Double(W), sy = Double(ph) / Double(H)
    func px(_ x: Int, _ y: Int) -> RGB {
        let i = (min(max(0, Int(Double(y) * sy)), ph - 1) * pw + min(max(0, Int(Double(x) * sx)), pw - 1)) * 4
        return RGB(Double(buf[i]), Double(buf[i + 1]), Double(buf[i + 2])) / 255
    }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = langs
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    // 한 줄로 읽혔어도 단어 사이가 줄 높이보다 넓게 떨어져 있으면 따로 놓인 글자다
    // (제목 끝 단어와 그 오른쪽 "Page 2 Next In 0:07"): 나눠서 따로 판단한다
    func pieces(_ obs: VNRecognizedTextObservation) -> [(String, Float, CGRect)] {
        guard let cand = obs.topCandidates(1).first else { return [] }
        let s = cand.string, b = obs.boundingBox
        let words = (try! NSRegularExpression(pattern: "\\S+")).matches(in: s, range: NSRange(s.startIndex..., in: s))
            .compactMap { m -> (Range<String.Index>, CGRect)? in
                guard let r = Range(m.range, in: s), let wb = try? cand.boundingBox(for: r)?.boundingBox else { return nil }
                return (r, wb)
            }
        guard words.count > 1 else { return [(s, cand.confidence, b)] }
        var groups = [[words[0]]]
        for wd in words.dropFirst() {
            if (wd.1.minX - groups[groups.count - 1].last!.1.maxX) * Double(W) > b.height * Double(H) {
                groups.append([wd])
            } else {
                groups[groups.count - 1].append(wd)
            }
        }
        return groups.map { g in
            (String(s[g.first!.0.lowerBound..<g.last!.0.upperBound]), cand.confidence,
             CGRect(x: g.first!.1.minX, y: b.minY, width: g.last!.1.maxX - g.first!.1.minX, height: b.height))
        }
    }
    let items: [[String: Any]] = (req.results ?? []).flatMap(pieces).map { text, conf, b in
        let x = Int(b.minX * Double(W)), w = Int(b.width * Double(W))
        let y = Int((1 - b.maxY) * Double(H)), h = max(1, Int(b.height * Double(H)))
        // 상자 안쪽 픽셀: 가장 흔한 색 = 배경, 배경과 확실히 다른 색 평균 = 글자색,
        // 배경색이나 글자색에 가까운 픽셀 비율 = 2색 글자 정도 (그래픽 글자면 높고, 사진 위 글자면 낮다)
        var inside: [RGB] = []
        for yy in stride(from: y, through: y + h, by: 2) { for xx in stride(from: x, through: x + w, by: 2) { inside.append(px(xx, yy)) } }
        var buckets: [SIMD3<Int>: [RGB]] = [:]
        for c in inside { buckets[SIMD3<Int>(c * 10, rounding: .down), default: []].append(c) }
        let mode = buckets.values.max { $0.count < $1.count }!
        let bg = mode.reduce(RGB.zero, +) / Double(mode.count)
        let glyph = inside.filter { l1($0, bg) > 0.6 }
        let fg = glyph.isEmpty ? RGB(1, 1, 1) : glyph.reduce(RGB.zero, +) / Double(glyph.count)
        let solid = Double(inside.filter { l1($0, bg) < 0.25 || l1($0, fg) < 0.35 }.count) / Double(inside.count)

        // 픽셀 종류: 0 배경, 1 글자(배경~글자색 사이: 획과 가장자리), 2 그 밖(테두리·사진 등 다른 그래픽)
        let span = simd_distance(bg, fg)
        func kind(_ p: RGB) -> Int {
            if l1(p, bg) < 0.25 { return 0 }
            return simd_distance(p, bg) + simd_distance(p, fg) <= span * 1.2 + 0.1 ? 1 : 2
        }
        func count(_ cols: [Int], _ r: Int) -> Int { cols.filter { kind(px($0, r)) == 1 }.count }
        // 대문자 띠: 상자 안에서 가장 촘촘한 줄부터 아래로는 성겨지기 직전까지(기준선, 아래로 내린 획은 성기다),
        // 위로는 글자 픽셀이 끊기기 직전까지. 줄 간격이 좁아 이웃 줄이 상자에 걸쳐도 넘어가지 않는다.
        let boxCols = Array(stride(from: x, through: x + w, by: 2))
        let counts = (y...(y + h)).map { r -> Int in
            let n = count(boxCols, r)
            return n * 10 >= boxCols.count * 9 ? 0 : n                    // 거의 다 글자색인 줄은 테두리·밑줄
        }
        let peak = counts.max() ?? 0
        var bi = counts.firstIndex(of: peak) ?? 0, ti = bi
        while bi + 1 < counts.count && counts[bi + 1] * 10 >= peak * 3 { bi += 1 }
        while ti > 0 && counts[ti - 1] * 100 > peak * 3 { ti -= 1 }
        let top = y + ti, base = y + bi + 1, capH = max(1, base - top)
        let dens = Double(counts[ti...bi].reduce(0, +)) / Double(max(1, boxCols.count * capH))

        // 상자 가장자리에서 바깥으로 한 줄씩 보며 이 줄의 글자 픽셀이 이어지는 데까지 넓힌다 (지울 범위).
        // 다른 그래픽이 나오거나, 한 줄이 거의 다 글자색(테두리·밑줄)이거나, 이웃 줄 몸통(촘촘한 줄)이 나오거나,
        // 빈 줄이 gap개 넘게 이어지면 멈춘다.
        func grow(_ from: Int, _ step: Int, _ limit: Int, _ gap: Int, _ dense: Int, _ line: (Int) -> [RGB]) -> Int {
            var edge = from - step, empty = 0
            for c in stride(from: from, through: from + step * limit, by: step) {
                let ks = line(c).map(kind)
                let text = ks.filter { $0 == 1 }.count, other = ks.filter { $0 == 2 }.count
                if other > max(1, ks.count / 8) || text * 10 >= ks.count * 9 || text > dense { break }
                if text > 0 { edge = c; empty = 0 } else { empty += 1; if empty > gap { break } }
            }
            return edge
        }
        let band = Array(top...(base + capH / 4))                     // 대문자 띠 + 아래로 내린 획
        // 인식 상자가 글자보다 넓게 잡혀 테두리에 걸치기도 한다: 상자 안쪽에서 실제 첫 글자 열부터 시작
        func firstInk(_ from: Int, _ step: Int) -> Int {
            for c in stride(from: from, through: x + w / 2, by: step) {
                let ks = band.map { kind(px(c, $0)) }
                let text = ks.filter { $0 == 1 }.count, other = ks.filter { $0 == 2 }.count
                if text > 0 && other <= max(1, ks.count / 8) && text * 10 < ks.count * 9 { return c }
            }
            return from
        }
        let x0 = grow(firstInk(x, 1) - 1, -1, capH, capH / 2, .max) { c in band.map { px(c, $0) } }
        let x1 = grow(firstInk(x + w, -1) + 1, 1, capH, capH / 2, .max) { c in band.map { px(c, $0) } }
        let cols = Array(stride(from: x0, through: x1, by: 2))
        let dense = cols.count * peak * 35 / (100 * max(1, boxCols.count))
        let y0 = grow(top - 1, -1, capH / 2, max(2, capH / 8), dense) { r in cols.map { px($0, r) } }
        let y1 = grow(base, 1, capH / 2, max(2, capH / 8), dense) { r in cols.map { px($0, r) } }
        // 글머리표: 맨 앞 글자 덩어리가 작고(대문자 높이 이하) 그 뒤 빈칸이 넓으면(0.25 이상) 글머리표다.
        // 글머리표가 글자와 다른 색이면 이미 x0 밖이라 판별되지 않는다 (x0이 곧 첫 글자 시작)
        let inked = { (c: Int) in (top..<base).filter { kind(px(c, $0)) == 1 }.count >= 2 }   // 대문자 띠만, 잡음 한 점은 무시
        var lead: [Int] = []
        if let a = (x0...x1).first(where: inked), let b = (a...x1).first(where: { !inked($0) }),
           let c = (b...x1).first(where: inked), b - a <= capH, (c - b) * 4 >= capH {
            lead = [b, c]
        }
        return ["text": text, "conf": conf, "x": x, "y": y, "w": w, "h": h,
                "bg": [bg.x, bg.y, bg.z], "fg": [fg.x, fg.y, fg.z], "solid": solid,
                "ink": [x0, y0, x1 + 1, y1 + 1], "cap": [top, base], "dens": dens, "lead": lead]
    }
    FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: items))
}

func overlay(_ jsonPath: String, _ out: String) {
    let blocks = try! JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: jsonPath))) as! [[String: Any]]
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: W, pixelsHigh: H, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext
    ctx.textMatrix = .identity
    func color(_ v: Any?) -> CGColor { let c = (v as! [NSNumber]).map { CGFloat($0.doubleValue) }; return CGColor(red: c[0], green: c[1], blue: c[2], alpha: 1) }
    let num = { (d: [String: Any], k: String) in CGFloat((d[k] as? NSNumber)?.doubleValue ?? 0) }
    for b in blocks {                         // 1차: 지우기
        for slot in b["slots"] as! [[String: Any]] {
            let f = (slot["fill"] as! [NSNumber]).map { CGFloat($0.doubleValue) }
            ctx.setFillColor(color(slot["bg"]))
            ctx.fill(CGRect(x: f[0], y: CGFloat(H) - f[1] - f[3], width: f[2], height: f[3]))
        }
    }
    for b in blocks {                         // 2차: 쓰기
        let slots = b["slots"] as! [[String: Any]]
        let fg = color(b["fg"])
        // 원문 굵기(대문자 띠 안 글자 픽셀 비율)에 맞춘 글꼴: 굵고 촘촘한 제목 / 보통 본문 / 가는 글씨
        let dens = num(b, "dens")
        let face = dens >= 0.38 ? "AppleSDGothicNeo-ExtraBold" : dens >= 0.31 ? "AppleSDGothicNeo-Bold" : "AppleSDGothicNeo-SemiBold"
        let font = { (s: CGFloat) in NSFont(name: face, size: s)! }
        // 한글 글자 높이(글리프 상자)를 원문 대문자 높이에 맞춘다
        var chars = Array("한국말".utf16), glyphs = [CGGlyph](repeating: 0, count: chars.count)
        CTFontGetGlyphsForCharacters(font(100), &chars, &glyphs, chars.count)
        let ref = CTFontGetBoundingRectsForGlyphs(font(100), .horizontal, &glyphs, nil, glyphs.count)
        let capH = slots.map { num($0, "h") }.sorted()[slots.count / 2]
        let size0 = capH * 100 / ref.height
        func line(_ t: String, _ s: CGFloat) -> CTLine {
            CTLineCreateWithAttributedString(NSAttributedString(string: t, attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): font(s),
                NSAttributedString.Key(kCTForegroundColorAttributeName as String): fg]))
        }
        // 번역문을 모든 줄 자리에 빠짐없이 나눈다: 지운 자리는 반드시 번역문으로 채운다.
        // 각 줄 자리 너비 비율만큼 글자를 배분하고, 가능하면 공백에서 끊는다 (단어가 모자라면 글자 단위로).
        let ko = Array((b["ko"] as! String))
        let slotTotal = slots.reduce(0) { $0 + num($1, "w") }
        var lines: [String] = []
        var pos = 0
        for (i, slot) in slots.enumerated() {
            if i == slots.count - 1 { lines.append(String(ko[min(pos, ko.count)...]).trimmingCharacters(in: .whitespaces)); break }
            let target = pos + Int((Double(ko.count) * Double(num(slot, "w") / slotTotal)).rounded())
            let maxEnd = ko.count - (slots.count - i - 1)          // 남은 줄마다 최소 한 글자
            var cut = min(max(target, pos + 1), maxEnd)
            // 목표 지점 근처(±6글자)의 공백에서 끊기
            if pos + 1 <= maxEnd,
               let sp = (max(pos + 1, cut - 6)...min(maxEnd, cut + 6)).filter({ ko[$0 - 1] == " " }).min(by: { abs($0 - cut) < abs($1 - cut) }) {
                cut = sp
            }
            lines.append(String(ko[min(pos, ko.count)..<max(min(cut, ko.count), min(pos, ko.count))]).trimmingCharacters(in: .whitespaces))
            pos = cut
        }
        for (i, slot) in slots.enumerated() where i < lines.count && !lines[i].isEmpty {
            let x = num(slot, "x"), y = num(slot, "y"), w = num(slot, "w"), h = num(slot, "h")
            var s = size0
            var tw = CGFloat(CTLineGetTypographicBounds(line(lines[i], s), nil, nil, nil))
            var scaleX: CGFloat = 1
            if tw > w { scaleX = max(0.7, w / tw) }                    // 먼저 옆으로 좁히고
            while tw * scaleX > w && s > size0 * 0.6 {                  // 그래도 넘치면 줄인다
                s *= 0.95
                tw = CGFloat(CTLineGetTypographicBounds(line(lines[i], s), nil, nil, nil))
            }
            // 한글 글리프 상자 가운데를 원문 대문자 띠 가운데에
            let baseline = CGFloat(H) - (y + h / 2) - ref.midY * s / 100
            ctx.saveGState()
            ctx.translateBy(x: x, y: baseline)
            ctx.scaleBy(x: scaleX, y: 1)
            ctx.textPosition = .zero
            CTLineDraw(line(lines[i], s), ctx)
            ctx.restoreGState()
        }
    }
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
}

func translate(_ src: String) async {
    let source = Locale.Language(identifier: src), target = Locale.Language(identifier: "ko")
    guard await LanguageAvailability().status(from: source, to: target) == .installed else {
        FileHandle.standardError.write("\(src)→ko 번역 언어팩 없음\n".data(using: .utf8)!)
        exit(3)
    }
    let session = TranslationSession(installedSource: source, target: target)
    while let line = readLine() {
        let texts = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String] ?? []
        var out = texts.map { _ in "" }
        let requests = texts.enumerated().map { TranslationSession.Request(sourceText: $1, clientIdentifier: String($0)) }
        for r in (try? await session.translations(from: requests)) ?? [] {
            if let i = Int(r.clientIdentifier ?? "") { out[i] = r.targetText }
        }
        print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
        fflush(stdout)
    }
}

let a = CommandLine.arguments
switch a.count > 1 ? a[1] : "" {
case "analyze": analyze(a[2], a.count > 3 ? a[3].components(separatedBy: ",") : ["en-US"])
case "overlay": overlay(a[2], a[3])
case "translate": await translate(a[2])
default:
    FileHandle.standardError.write("usage: burnkit analyze <img> [langs] | overlay <blocks.json> <out.png> | translate <en|ja>\n".data(using: .utf8)!)
    exit(2)
}
