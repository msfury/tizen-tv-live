// 화면 속 외국어를 영상 안에서 한국어로 바꾸기 위한 도구 (macOS Vision/AppKit). server/burnin.py가 부른다.
//   burnkit analyze <frame.png> [en-US,ja-JP]
//     → JSON: 글자 줄마다 {text, conf, x,y,w,h (1920×1080 px), bg[rgb], fg[rgb], solid}
//        bg = 줄 안에서 가장 흔한 색, fg = 배경과 확실히 다른 픽셀 평균, solid = 배경·글자색에 가까운 픽셀 비율
//        (단색 띠 위 그래픽 글자면 높고, 사진·장면 속 글자면 낮다)
//   burnkit overlay <blocks.json> <out.png>
//     → 1920×1080 투명 PNG. 모든 줄 자리(fill)를 배경색으로 지운 뒤, 번역문을 줄 자리 너비 비율대로 빠짐없이 나눠
//        원래 줄 높이·글자색으로 그린다 (넘치면 옆으로 좁히고, 그래도 넘치면 줄임).
//     blocks.json = [{"slots": [{"x","y","w","h","bg","fill":[x,y,w,h]}], "fg": [r,g,b], "ko": "..."}]
// 빌드: scripts/build-ocr.sh
import AppKit
import Foundation
import Vision

let W = 1920, H = 1080

func analyze(_ path: String, _ langs: [String]) {
    let cg = NSImage(contentsOfFile: path)!.cgImage(forProposedRect: nil, context: nil, hints: nil)!
    let bmp = NSBitmapImageRep(cgImage: cg)
    let sx = Double(cg.width) / Double(W), sy = Double(cg.height) / Double(H)
    func px(_ x: Int, _ y: Int) -> [Double] {
        guard let c = bmp.colorAt(x: min(max(0, Int(Double(x) * sx)), cg.width - 1), y: min(max(0, Int(Double(y) * sy)), cg.height - 1))?
            .usingColorSpace(.deviceRGB) else { return [0, 0, 0] }
        return [Double(c.redComponent), Double(c.greenComponent), Double(c.blueComponent)]
    }
    func dist(_ a: [Double], _ b: [Double]) -> Double { zip(a, b).reduce(0) { $0 + abs($1.0 - $1.1) } }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = langs
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    let items: [[String: Any]] = (req.results ?? []).compactMap { obs in
        guard let cand = obs.topCandidates(1).first else { return nil }
        let b = obs.boundingBox
        let x = Int(b.minX * Double(W)), w = Int(b.width * Double(W))
        let y = Int((1 - b.maxY) * Double(H)), h = Int(b.height * Double(H))
        // 상자 안쪽 픽셀: 가장 흔한 색 = 배경, 배경과 확실히 다른 색 평균 = 글자색,
        // 배경색이나 글자색에 가까운 픽셀 비율 = 2색 글자 정도 (그래픽 글자면 높고, 사진 위 글자면 낮다)
        var inside: [[Double]] = []
        for yy in stride(from: y, through: y + h, by: 2) { for xx in stride(from: x, through: x + w, by: 2) { inside.append(px(xx, yy)) } }
        var buckets: [String: [[Double]]] = [:]
        for c in inside { buckets[c.map { String(Int($0 * 10)) }.joined(separator: ","), default: []].append(c) }
        let mode = buckets.values.max { $0.count < $1.count }!
        let bg = (0..<3).map { i in mode.reduce(0) { $0 + $1[i] } / Double(mode.count) }
        let glyph = inside.filter { dist($0, bg) > 0.6 }
        let fg = glyph.isEmpty ? [1.0, 1.0, 1.0] : (0..<3).map { i in glyph.reduce(0) { $0 + $1[i] } / Double(glyph.count) }
        let solid = Double(inside.filter { dist($0, bg) < 0.25 || dist($0, fg) < 0.35 }.count) / Double(inside.count)
        return ["text": cand.string, "conf": cand.confidence, "x": x, "y": y, "w": w, "h": h,
                "bg": bg, "solid": solid, "fg": fg]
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
    func color(_ v: Any?) -> NSColor { let c = (v as! [NSNumber]).map { CGFloat($0.doubleValue) }; return NSColor(red: c[0], green: c[1], blue: c[2], alpha: 1) }
    for b in blocks {                         // 1차: 지우기
        for slot in b["slots"] as! [[String: Any]] {
            let f = (slot["fill"] as! [NSNumber]).map { CGFloat($0.doubleValue) }
            color(slot["bg"]).setFill()
            NSBezierPath(rect: NSRect(x: f[0], y: CGFloat(H) - f[1] - f[3], width: f[2], height: f[3])).fill()
        }
    }
    for b in blocks {                         // 2차: 쓰기
        let slots = b["slots"] as! [[String: Any]]
        let num = { (d: [String: Any], k: String) in CGFloat((d[k] as! NSNumber).doubleValue) }
        let fg = color(b["fg"])
        let size0 = slots.map { num($0, "h") }.sorted()[slots.count / 2] * 0.9
        let font = { (s: CGFloat) in NSFont(name: "AppleSDGothicNeo-Bold", size: s)! }
        let width = { (t: String, s: CGFloat) in (t as NSString).size(withAttributes: [.font: font(s)]).width }
        // 번역문을 모든 줄 자리에 빠짐없이 나눈다: 지운 자리는 반드시 번역문으로 채운다.
        // 각 줄 자리 너비 비율만큼 글자를 배분하고, 가능하면 공백에서 끊는다 (단어가 모자라면 글자 단위로).
        let ko = Array((b["ko"] as! String))
        let slotTotal = slots.reduce(0) { $0 + num($1, "w") }
        var lines: [String] = []
        var pos = 0
        for (i, slot) in slots.enumerated() {
            let remainingSlots = slots.count - i
            if i == slots.count - 1 { lines.append(String(ko[pos...]).trimmingCharacters(in: .whitespaces)); break }
            let target = pos + Int((Double(ko.count) * Double(num(slot, "w") / slotTotal)).rounded())
            let maxEnd = ko.count - (remainingSlots - 1)          // 남은 줄마다 최소 한 글자
            var cut = min(max(target, pos + 1), maxEnd)
            // 목표 지점 근처(±6글자)의 공백에서 끊기
            if let sp = (max(pos + 1, cut - 6)...min(maxEnd, cut + 6)).min(by: { abs($0 - cut) < abs($1 - cut) && ko[$0 - 1] == " " || (ko[$0 - 1] == " " && ko[$1 - 1] != " ") }),
               ko[sp - 1] == " " { cut = sp }
            lines.append(String(ko[pos..<cut]).trimmingCharacters(in: .whitespaces))
            pos = cut
        }
        for (i, slot) in slots.enumerated() {
            let x = num(slot, "x"), y = num(slot, "y"), w = num(slot, "w"), h = num(slot, "h")
            guard i < lines.count else { continue }
            var s = size0
            var tw = width(lines[i], s)
            var scaleX: CGFloat = 1
            if tw > w { scaleX = max(0.72, w / tw) }                  // 먼저 옆으로 좁히고
            while tw * scaleX > w && s > h * 0.6 { s *= 0.94; tw = width(lines[i], s) }   // 그래도 넘치면 줄인다
            let attr: [NSAttributedString.Key: Any] = [.font: font(s), .foregroundColor: fg]
            let th = (lines[i] as NSString).size(withAttributes: attr).height
            ctx.saveGState()
            ctx.translateBy(x: x, y: CGFloat(H) - y - h / 2 - th / 2)
            ctx.scaleBy(x: scaleX, y: 1)
            (lines[i] as NSString).draw(at: .zero, withAttributes: attr)
            ctx.restoreGState()
        }
    }
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
}

let a = CommandLine.arguments
switch a.count > 1 ? a[1] : "" {
case "analyze": analyze(a[2], a.count > 3 ? a[3].components(separatedBy: ",") : ["en-US"])
case "overlay": overlay(a[2], a[3])
default: FileHandle.standardError.write("usage: burnkit analyze <png> | overlay <blocks.json> <out.png>\n".data(using: .utf8)!); exit(2)
}
