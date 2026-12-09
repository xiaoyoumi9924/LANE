import AppKit

guard CommandLine.arguments.count > 1 else {
    fputs("Usage: Icon.swift <output-dir>\n", stderr)
    exit(1)
}
let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let pixels = size * scale
        guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                                            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else {
            fputs("Failed to allocate bitmap for \(pixels)px\n", stderr)
            exit(1)
        }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        let transform = AffineTransform(scaleByX: CGFloat(pixels) / 128, byY: CGFloat(pixels) / 128)
        (transform as NSAffineTransform).concat()
        let background = NSBezierPath(roundedRect: NSRect(x: 9, y: 9, width: 110, height: 110),
                                      xRadius: 25, yRadius: 25)
        NSGradient(starting: NSColor(srgbRed: 0.11, green: 0.22, blue: 0.37, alpha: 1),
                   ending: NSColor(srgbRed: 0.05, green: 0.11, blue: 0.21, alpha: 1))?
            .draw(in: background, angle: -55)
        let wire = NSBezierPath()
        wire.move(to: NSPoint(x: 36, y: 64))
        wire.line(to: NSPoint(x: 60, y: 64))
        wire.curve(to: NSPoint(x: 83, y: 86), controlPoint1: NSPoint(x: 72, y: 64),
                   controlPoint2: NSPoint(x: 68, y: 86))
        wire.move(to: NSPoint(x: 60, y: 64))
        wire.curve(to: NSPoint(x: 83, y: 42), controlPoint1: NSPoint(x: 72, y: 64),
                   controlPoint2: NSPoint(x: 68, y: 42))
        wire.lineWidth = 5
        wire.lineCapStyle = .round
        NSColor(srgbRed: 0.58, green: 0.74, blue: 1, alpha: 1).setStroke()
        wire.stroke()
        NSColor.white.setFill()
        for (x, y) in [(36, 64), (87, 86), (87, 42)] {
            NSBezierPath(ovalIn: NSRect(x: x - 6, y: y - 6, width: 12, height: 12)).fill()
        }
        NSGraphicsContext.restoreGraphicsState()
        let suffix = scale == 2 ? "@2x" : ""
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            fputs("Failed to encode PNG for \(pixels)px\n", stderr)
            exit(1)
        }
        try png.write(to: folder.appendingPathComponent("icon_\(size)x\(size)\(suffix).png"))
    }
}
