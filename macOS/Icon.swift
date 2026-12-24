import AppKit

guard CommandLine.arguments.count > 1 else {
    fputs("Usage: Icon.swift <output-dir>\n", stderr)
    exit(1)
}

let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)

func drawLaneIcon(ctx: CGContext) {
    // 1. macOS squircle ceramic lavender backdrop (128x128 logical space, origin bottom-left)
    let cardRect = CGRect(x: 10, y: 10, width: 108, height: 108)
    let cardPath = NSBezierPath(roundedRect: cardRect, xRadius: 25, yRadius: 25)

    ctx.saveGState()
    cardPath.addClip()

    let bgGrad = NSGradient(colorsAndLocations:
        (NSColor(srgbRed: 0.985, green: 0.975, blue: 1.000, alpha: 1.0), 0.0),
        (NSColor(srgbRed: 0.935, green: 0.910, blue: 0.996, alpha: 1.0), 0.52),
        (NSColor(srgbRed: 0.855, green: 0.812, blue: 0.985, alpha: 1.0), 1.0)
    )
    bgGrad?.draw(in: cardPath, angle: -52)

    // Subtle radial bloom behind the globe
    if let bloom = NSGradient(starting: NSColor(srgbRed: 0.55, green: 0.43, blue: 0.98, alpha: 0.22),
                              ending: NSColor(srgbRed: 0.55, green: 0.43, blue: 0.98, alpha: 0.0)) {
        bloom.draw(in: NSBezierPath(ovalIn: CGRect(x: 14, y: 14, width: 100, height: 100)),
                   relativeCenterPosition: NSPoint(x: 0.0, y: 0.0))
    }

    // Top inner ceramic specular highlight
    let topShine = NSBezierPath(roundedRect: CGRect(x: 11, y: 11, width: 106, height: 106), xRadius: 24, yRadius: 24)
    NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.72).setStroke()
    topShine.lineWidth = 1.6
    topShine.stroke()
    ctx.restoreGState()

    // Soft outer hairline for definition on both light & dark macOS docks
    NSColor(srgbRed: 0.49, green: 0.36, blue: 0.86, alpha: 0.22).setStroke()
    cardPath.lineWidth = 1.2
    cardPath.stroke()

    // 2. Soft floor shadow under globe
    if let shadowGrad = NSGradient(starting: NSColor(srgbRed: 0.32, green: 0.20, blue: 0.74, alpha: 0.30),
                                   ending: NSColor(srgbRed: 0.32, green: 0.20, blue: 0.74, alpha: 0.0)) {
        shadowGrad.draw(in: NSBezierPath(ovalIn: CGRect(x: 32, y: 20, width: 64, height: 18)),
                        relativeCenterPosition: NSPoint(x: 0, y: 0))
    }

    let cx: CGFloat = 64
    let cy: CGFloat = 65
    let r: CGFloat = 33

    // 3. Back orbital ring (tilted +26 deg in bottom-left Y-up coordinates)
    ctx.saveGState()
    ctx.translateBy(x: cx, y: cy - 1)
    ctx.rotate(by: 26 * .pi / 180)
    let backOrbit = NSBezierPath(ovalIn: CGRect(x: -44, y: -16.5, width: 88, height: 33))
    NSColor(srgbRed: 0.62, green: 0.46, blue: 0.99, alpha: 0.50).setStroke()
    backOrbit.lineWidth = 3.6
    backOrbit.stroke()
    ctx.restoreGState()

    // 4. 3D Blue-Purple Glass Globe
    let globeRect = CGRect(x: cx - r, y: cy - r, width: r * 2, height: r * 2)
    let globePath = NSBezierPath(ovalIn: globeRect)

    ctx.saveGState()
    globePath.addClip()

    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let globeColors = [
        CGColor(colorSpace: colorSpace, components: [0.94, 0.97, 1.00, 1.0])!,
        CGColor(colorSpace: colorSpace, components: [0.56, 0.70, 1.00, 1.0])!,
        CGColor(colorSpace: colorSpace, components: [0.43, 0.35, 0.96, 1.0])!,
        CGColor(colorSpace: colorSpace, components: [0.27, 0.16, 0.80, 1.0])!,
        CGColor(colorSpace: colorSpace, components: [0.58, 0.44, 0.99, 1.0])!,
    ] as CFArray
    let locations: [CGFloat] = [0.0, 0.28, 0.62, 0.88, 1.0]
    if let radial = CGGradient(colorsSpace: colorSpace, colors: globeColors, locations: locations) {
        ctx.drawRadialGradient(
            radial,
            startCenter: CGPoint(x: cx - 10, y: cy + 12),
            startRadius: 2,
            endCenter: CGPoint(x: cx + 2, y: cy - 2),
            endRadius: r * 1.18,
            options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
        )
    }

    // Luminous latitude & longitude grid lines
    NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.72).setStroke()

    let centerMeridian = NSBezierPath()
    centerMeridian.move(to: NSPoint(x: cx, y: cy - r))
    centerMeridian.line(to: NSPoint(x: cx, y: cy + r))
    centerMeridian.lineWidth = 2.0
    centerMeridian.stroke()

    let innerMeridian = NSBezierPath(ovalIn: CGRect(x: cx - 16.5, y: cy - r, width: 33, height: r * 2))
    innerMeridian.lineWidth = 2.1
    NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.76).setStroke()
    innerMeridian.stroke()

    let equator = NSBezierPath()
    equator.move(to: NSPoint(x: cx - r, y: cy))
    equator.line(to: NSPoint(x: cx + r, y: cy))
    equator.lineWidth = 2.1
    NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.78).setStroke()
    equator.stroke()

    let upperLat = NSBezierPath()
    upperLat.move(to: NSPoint(x: cx - 28, y: cy + 15.5))
    upperLat.curve(to: NSPoint(x: cx + 28, y: cy + 15.5),
                   controlPoint1: NSPoint(x: cx - 12, y: cy + 11.5),
                   controlPoint2: NSPoint(x: cx + 12, y: cy + 11.5))
    upperLat.lineWidth = 1.9
    NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.62).setStroke()
    upperLat.stroke()

    let lowerLat = NSBezierPath()
    lowerLat.move(to: NSPoint(x: cx - 28, y: cy - 15.5))
    lowerLat.curve(to: NSPoint(x: cx + 28, y: cy - 15.5),
                   controlPoint1: NSPoint(x: cx - 12, y: cy - 11.5),
                   controlPoint2: NSPoint(x: cx + 12, y: cy - 11.5))
    lowerLat.lineWidth = 1.9
    NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.56).setStroke()
    lowerLat.stroke()

    // Top-left glass specular highlight
    ctx.saveGState()
    ctx.translateBy(x: cx - 11, y: cy + 16)
    ctx.rotate(by: 24 * .pi / 180)
    if let shine = NSGradient(starting: NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.55),
                              ending: NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.0)) {
        shine.draw(in: NSBezierPath(ovalIn: CGRect(x: -16, y: -9, width: 32, height: 18)),
                   relativeCenterPosition: NSPoint(x: 0, y: 0))
    }
    ctx.restoreGState()

    // Inner glass rim glow
    NSColor(srgbRed: 0.90, green: 0.88, blue: 1.0, alpha: 0.55).setStroke()
    globePath.lineWidth = 2.0
    globePath.stroke()
    ctx.restoreGState()

    // 5. Front glowing orbital ribbon (passes in front of globe from bottom-left to top-right)
    let frontArc = NSBezierPath()
    frontArc.move(to: NSPoint(x: 24, y: 42))
    frontArc.curve(to: NSPoint(x: 104, y: 83),
                   controlPoint1: NSPoint(x: 42, y: 36),
                   controlPoint2: NSPoint(x: 92, y: 58))
    frontArc.lineCapStyle = .round

    // Outer violet halo
    NSColor(srgbRed: 0.56, green: 0.38, blue: 0.98, alpha: 0.48).setStroke()
    frontArc.lineWidth = 8.0
    frontArc.stroke()

    // Core luminous pearl-lavender stroke
    NSColor(srgbRed: 0.96, green: 0.95, blue: 1.00, alpha: 0.96).setStroke()
    frontArc.lineWidth = 4.2
    frontArc.stroke()

    // 6. Bottom-left 3D glass satellite orb
    let orbCenter = CGPoint(x: 25.5, y: 42.5)
    let orbR: CGFloat = 6.5
    let orbPath = NSBezierPath(ovalIn: CGRect(x: orbCenter.x - orbR, y: orbCenter.y - orbR,
                                              width: orbR * 2, height: orbR * 2))
    ctx.saveGState()
    orbPath.addClip()
    let orbColors = [
        CGColor(colorSpace: colorSpace, components: [1.00, 1.00, 1.00, 1.0])!,
        CGColor(colorSpace: colorSpace, components: [0.58, 0.47, 0.99, 1.0])!,
        CGColor(colorSpace: colorSpace, components: [0.30, 0.19, 0.78, 1.0])!,
    ] as CFArray
    if let orbGrad = CGGradient(colorsSpace: colorSpace, colors: orbColors, locations: [0.0, 0.52, 1.0]) {
        ctx.drawRadialGradient(
            orbGrad,
            startCenter: CGPoint(x: orbCenter.x - 2, y: orbCenter.y + 2),
            startRadius: 0.5,
            endCenter: orbCenter,
            endRadius: orbR * 1.15,
            options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
        )
    }
    ctx.restoreGState()
}

for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let pixels = size * scale
        guard let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: pixels,
            pixelsHigh: pixels,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ) else {
            fputs("Failed to allocate bitmap for \(pixels)px\n", stderr)
            exit(1)
        }
        NSGraphicsContext.saveGraphicsState()
        guard let nsCtx = NSGraphicsContext(bitmapImageRep: bitmap) else {
            fputs("Failed to create graphics context for \(pixels)px\n", stderr)
            exit(1)
        }
        NSGraphicsContext.current = nsCtx
        let cg = nsCtx.cgContext
        cg.setAllowsAntialiasing(true)
        cg.setShouldAntialias(true)
        let s = CGFloat(pixels) / 128.0
        cg.scaleBy(x: s, y: s)
        drawLaneIcon(ctx: cg)
        NSGraphicsContext.restoreGraphicsState()

        let suffix = scale == 2 ? "@2x" : ""
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            fputs("Failed to encode PNG for \(pixels)px\n", stderr)
            exit(1)
        }
        try png.write(to: folder.appendingPathComponent("icon_\(size)x\(size)\(suffix).png"))
    }
}
