import XCTest
@testable import IICommons

final class CoreParserTests: XCTestCase {
    func testParsesAnswerArtifactAppendChunk() {
        let json = """
        {
          "jsonrpc": "2.0",
          "result": {
            "artifactUpdate": {
              "append": true,
              "lastChunk": false,
              "artifact": {
                "artifactId": "answer",
                "parts": [
                  {"text": "hello"}
                ]
              }
            }
          }
        }
        """

        let chunk = A2AEventParser.parse(json)

        XCTAssertEqual(chunk?.text, "hello")
        XCTAssertEqual(chunk?.append, true)
        XCTAssertEqual(chunk?.isFinal, false)
    }

    func testParsesTerminalStatusMessage() {
        let json = """
        {
          "result": {
            "statusUpdate": {
              "status": {
                "state": "TASK_STATE_COMPLETED",
                "message": {
                  "parts": [
                    {"text": "done"}
                  ]
                }
              }
            }
          }
        }
        """

        let chunk = A2AEventParser.parse(json)

        XCTAssertEqual(chunk?.text, "done")
        XCTAssertEqual(chunk?.append, false)
        XCTAssertEqual(chunk?.isFinal, true)
    }

    func testEnrichesBareDocumentIdsButKeepsExistingLinks() {
        let markdown = """
        Read PMCID:PMC1234567 and [arXiv:2501.12345](/documents/arXiv:2501.12345).
        """

        let enriched = DocumentReferenceParser.enrichMarkdownLinks(markdown)

        XCTAssertTrue(enriched.contains("[PMCID:PMC1234567](/documents/PMCID:PMC1234567)"))
        XCTAssertTrue(enriched.contains("[arXiv:2501.12345](/documents/arXiv:2501.12345)"))
    }

    func testDocumentLinksEncodeDoiSlash() {
        let markdown = "Open DOI:10.1073/pnas.2410698122."

        let enriched = DocumentReferenceParser.enrichMarkdownLinks(markdown)

        XCTAssertTrue(enriched.contains(
            "[DOI:10.1073/pnas.2410698122](/documents/DOI:10.1073%2Fpnas.2410698122)"
        ))
    }

    func testApiIdentifierEncodingKeepsColonButEscapesSlash() {
        let encoded = APIClient.encodeIdentifier(
            "DOI:10.1073/pnas.2410698122"
        )

        XCTAssertEqual(encoded, "DOI:10.1073%2Fpnas.2410698122")
    }

    func testInternationalAndMunicipalPolicyReferences() {
        let uuid = "00000000-0000-0000-0000-000000000001"
        for code in ["SG", "UK", "KZ", "EU", "UN", "EAEU", "US-FL-MIAMI-DADE"] {
            let identifier = "Policy:\(code):\(uuid)"
            XCTAssertEqual(DocumentReferenceParser.firstReference(in: identifier), identifier)
            XCTAssertTrue(DocumentReferenceParser.enrichMarkdownLinks(identifier)
                .contains("/documents/\(identifier)"))
        }
    }
}
