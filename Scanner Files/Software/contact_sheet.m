// Build with clang -fobjc-arc -framework Foundation -framework CoreGraphics -framework CoreText
// -framework ImageIO -I/opt/homebrew/opt/jpeg-turbo/include -L/opt/homebrew/opt/jpeg-turbo/lib -ljpeg
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <CoreText/CoreText.h>
#import <ImageIO/ImageIO.h>
#include <jpeglib.h>

static const int margin = 84, gutter = 48, cellWidth = 1092, cellHeight = 728;
static const int headerHeight = 230, rowHeight = 849, bottom = 4;
static const int renderScale = 2;

static void label(CGContextRef canvas, NSString *text, NSString *fontName, CGFloat size,
                  CGFloat x, CGFloat y, CGFloat maxWidth, BOOL right, CGFloat ink) {
    CTFontRef font = CTFontCreateWithName((__bridge CFStringRef)fontName, size, NULL);
    CGColorRef color = CGColorCreateGenericRGB(ink, ink + .009, ink + .003, 1);
    NSDictionary *attrs = @{(__bridge NSString *)kCTFontAttributeName: (__bridge id)font,
                            (__bridge NSString *)kCTForegroundColorAttributeName: (__bridge id)color};
    NSAttributedString *value = [[NSAttributedString alloc] initWithString:text attributes:attrs];
    CTLineRef line = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)value);
    CGFloat length = CTLineGetTypographicBounds(line, NULL, NULL, NULL);
    CGFloat scale = length > maxWidth ? maxWidth / length : 1;
    CGContextSaveGState(canvas);
    CGContextTranslateCTM(canvas, right ? x - length * scale : x, y);
    CGContextScaleCTM(canvas, scale, scale);
    CGContextSetTextPosition(canvas, 0, 0);
    CTLineDraw(line, canvas);
    CGContextRestoreGState(canvas);
    CFRelease(line);
    CGColorRelease(color);
    CFRelease(font);
}

// Write one band at a time so a long roll costs no more raster memory per column.
static CGContextRef band(int width, int height, CGColorSpaceRef space) {
    CGBitmapInfo format = (CGBitmapInfo)kCGImageAlphaNoneSkipLast | kCGBitmapByteOrder32Big;
    int pixelWidth = width * renderScale;
    CGContextRef ctx = CGBitmapContextCreate(NULL, pixelWidth, height * renderScale, 8,
                                             pixelWidth * 4, space, format);
    if (ctx) {
        CGContextScaleCTM(ctx, renderScale, renderScale);
        CGContextSetRGBFillColor(ctx, .981, .978, .969, 1);
        CGContextFillRect(ctx, CGRectMake(0, 0, width, height));
        CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
    }
    return ctx;
}

static void writeBand(j_compress_ptr jpg, CGContextRef ctx) {
    CGContextFlush(ctx);
    JSAMPROW pixels = CGBitmapContextGetData(ctx);
    size_t stride = CGBitmapContextGetBytesPerRow(ctx);
    for (size_t y = 0; y < CGBitmapContextGetHeight(ctx); y++) {
        JSAMPROW row = pixels + y * stride;
        jpeg_write_scanlines(jpg, &row, 1);
    }
    CGContextRelease(ctx);
}

static BOOL drawFrame(CGContextRef ctx, NSURL *url, int column) {
    CGImageSourceRef src = CGImageSourceCreateWithURL((__bridge CFURLRef)url, NULL);
    if (!src) return NO;
    NSDictionary *options = @{(__bridge NSString *)kCGImageSourceCreateThumbnailFromImageAlways: @YES,
                              (__bridge NSString *)kCGImageSourceCreateThumbnailWithTransform: @YES,
                              (__bridge NSString *)kCGImageSourceThumbnailMaxPixelSize: @(cellWidth * renderScale)};
    CGImageRef pic = CGImageSourceCreateThumbnailAtIndex(src, 0, (__bridge CFDictionaryRef)options);
    BOOL complete = pic && CGImageSourceGetStatusAtIndex(src, 0) == kCGImageStatusComplete;
    CFRelease(src);
    if (!complete) {
        if (pic) CGImageRelease(pic);
        return NO;
    }
    CGFloat w = CGImageGetWidth(pic), h = CGImageGetHeight(pic);
    CGFloat scale = fmin(cellWidth / w, cellHeight / h);
    CGFloat left = margin + column * (cellWidth + gutter);
    CGFloat top = CGBitmapContextGetHeight(ctx) / renderScale;
    CGFloat x = left + (cellWidth - w * scale) / 2;
    CGContextDrawImage(ctx, CGRectMake(x, top - (cellHeight + h * scale) / 2, w * scale, h * scale), pic);
    CGImageRelease(pic);
    label(ctx, url.lastPathComponent, @"Menlo", 32, left, top - cellHeight - 45, cellWidth, NO, .14);
    return YES;
}

static BOOL render(NSURL *folder, NSURL *output, NSArray<NSString *> *files) {
    NSUInteger count = files.count;
    NSUInteger maxLayoutDimension = JPEG_MAX_DIMENSION / renderScale;
    NSUInteger maxRows = (maxLayoutDimension - headerHeight - bottom) / rowHeight;
    NSUInteger columns = MAX(MIN(count, 2), (count + maxRows - 1) / maxRows);
    if (!count || columns > (maxLayoutDimension - 2 * margin + gutter) / (cellWidth + gutter)) {
        fprintf(stderr, "Frame count exceeds the size of one contact sheet at this resolution.\n");
        return NO;
    }
    NSUInteger rows = (count + columns - 1) / columns;
    int width = (int)(2 * margin + columns * (cellWidth + gutter) - gutter);
    int height = (int)(headerHeight + rows * rowHeight + bottom);
    CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef header = band(width, headerHeight, space);
    if (!header) { CGColorSpaceRelease(space); return NO; }
    label(header, @"Contact sheet", @"AvenirNext-Medium", 66, margin, headerHeight - 102, width - 2 * margin, NO, .13);
    label(header, folder.lastPathComponent, @"Menlo", 30, margin, headerHeight - 159, width - 2 * margin - 235, NO, .27);
    NSString *total = [NSString stringWithFormat:@"%lu %@", (unsigned long)count, count == 1 ? @"frame" : @"frames"];
    label(header, total, @"Menlo", 30, width - margin, headerHeight - 159, 230, YES, .27);
    CGContextSetRGBFillColor(header, .65, .66, .64, 1);
    CGContextFillRect(header, CGRectMake(margin, headerHeight - 197, width - 2 * margin, 2));

    FILE *file = fopen(output.fileSystemRepresentation, "wb");
    if (!file) { CGContextRelease(header); CGColorSpaceRelease(space); return NO; }
    struct jpeg_compress_struct jpg;
    struct jpeg_error_mgr errors;
    jpg.err = jpeg_std_error(&errors);
    jpeg_create_compress(&jpg);
    jpeg_stdio_dest(&jpg, file);
    jpg.image_width = width * renderScale;
    jpg.image_height = height * renderScale;
    jpg.input_components = 4;
    jpg.in_color_space = JCS_EXT_RGBX;
    jpeg_set_defaults(&jpg);
    jpeg_set_quality(&jpg, 94, TRUE);
    jpg.density_unit = 1;
    jpg.X_density = jpg.Y_density = 300 * renderScale;
    jpeg_start_compress(&jpg, TRUE);
    CFDataRef profile = CGColorSpaceCopyICCData(space);
    if (profile) {
        jpeg_write_icc_profile(&jpg, CFDataGetBytePtr(profile), (unsigned int)CFDataGetLength(profile));
        CFRelease(profile);
    }
    writeBand(&jpg, header);
    BOOL ok = YES;
    for (NSUInteger row = 0; ok && row < rows; row++) {
        CGContextRef ctx = band(width, rowHeight + (row + 1 == rows ? bottom : 0), space);
        if (!ctx) { ok = NO; break; }
        for (NSUInteger col = 0; col < columns && row * columns + col < count; col++) {
            @autoreleasepool {
                NSURL *url = [folder URLByAppendingPathComponent:files[row * columns + col]];
                if (!drawFrame(ctx, url, (int)col)) {
                    fprintf(stderr, "Could not read the scan %s\n", url.fileSystemRepresentation);
                    ok = NO;
                }
            }
            if (!ok) break;
        }
        if (ok) writeBand(&jpg, ctx);
        else CGContextRelease(ctx);
    }
    if (ok) jpeg_finish_compress(&jpg);
    jpeg_destroy_compress(&jpg);
    CGColorSpaceRelease(space);
    return fclose(file) == 0 && ok;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 3) return 1;
        NSURL *folder = [NSURL fileURLWithPath:@(argv[1]) isDirectory:YES];
        NSURL *output = [NSURL fileURLWithPath:@(argv[2])];
        NSData *manifest = [[NSFileHandle fileHandleWithStandardInput] readDataToEndOfFile];
        NSArray *files = [NSJSONSerialization JSONObjectWithData:manifest options:0 error:NULL];
        if (![files isKindOfClass:NSArray.class]) return 1;
        return render(folder, output, files) ? 0 : 1;
    }
}
