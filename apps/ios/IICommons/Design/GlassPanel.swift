import SwiftUI

struct GlassPanel: ViewModifier {
    var cornerRadius: CGFloat = 24
    var interactive: Bool = false

    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            if interactive {
                content.glassEffect(
                    .regular.interactive(),
                    in: .rect(cornerRadius: cornerRadius)
                )
            } else {
                content.glassEffect(
                    .regular,
                    in: .rect(cornerRadius: cornerRadius)
                )
            }
        } else {
            content
                .background(.ultraThinMaterial)
                .clipShape(RoundedRectangle(
                    cornerRadius: cornerRadius,
                    style: .continuous
                ))
        }
    }
}

extension View {
    func commonsGlass(
        cornerRadius: CGFloat = 24,
        interactive: Bool = false
    ) -> some View {
        modifier(GlassPanel(
            cornerRadius: cornerRadius,
            interactive: interactive
        ))
    }
}
