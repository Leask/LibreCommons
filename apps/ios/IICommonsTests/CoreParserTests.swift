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
}
